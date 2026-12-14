import json
from threading import RLock
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from src.apps.comic_gen.llm import DirectorShootingChunkError, ScriptProcessor, split_director_source
from src.apps.comic_gen.models import (
    ArtDirection,
    Character,
    DirectorPlanBeat,
    DirectorPlanCastBinding,
    DirectorPlanLighting,
    DirectorPlanLightingBaseline,
    DirectorPlanPropBinding,
    DirectorPlanSceneBinding,
    DirectorPlanShot,
    DirectorProfile,
    DirectorProfileRevision,
    DirectorShootingPlan,
    DirectorStoryMap,
    EpisodeAssetBinding,
    ExtraRosterEntry, ExtraShotInstance, Series,
    Prop,
    Scene,
    Script,
    StoryboardFrame,
)
from src.apps.comic_gen.pipeline import ComicGenPipeline
from src.apps.comic_gen.structured_evidence import source_version

SOURCE_TEXT = "场景 6 电影院 日 内\n沈夏和周涵牵手走向入口。"


def story_map():
    return DirectorStoryMap(
        source_revision=1,
        source_revision_id=f"source-r1:{source_version(SOURCE_TEXT)}",
        people=[{"person_id": "shen-xia", "display_name": "沈夏", "variant_character_ids": ["shen-xia-young"]}],
        phases=[{
            "phase_id": "phase-campus",
            "order": 0,
            "label": "大学阶段",
            "time_anchor": "毕业前",
            "events": [{
                "event_id": "event-cinema",
                "order": 0,
                "title": "走向电影院",
                "description": "沈夏与周涵牵手走向电影院入口。",
                "character_ids": ["shen-xia-young"],
                "dramatic_function": "建立两人的亲密状态。",
                "source_fact_ids": [],
                "evidence_status": "interpretation",
            }],
        }],
    )


def make_pipeline():
    from src.apps.comic_gen.models import Scene

    frame = StoryboardFrame(id="old-frame", scene_id="cinema", action_description="legacy frame")
    character = Character(id="shen-xia-young", name="沈夏（大学）", description="温婉的大学生", persona="沈夏")
    prop = Prop(id="ticket", name="电影票", description="一张电影票")
    profile = DirectorProfile(
        revision=3,
        content_hash="director-hash-v3",
        story_map=story_map(),
        execution_summary="校园关系以自然克制的双人镜头表现。",
    )
    script = Script(
        id="film",
        title="校园恋情",
        original_text=SOURCE_TEXT,
        characters=[character],
        scenes=[Scene(id="cinema", name="电影院入口", description="电影院入口")],
        props=[prop],
        frames=[frame],
        source_revision=1,
        art_direction=ArtDirection(
            selected_style_id="restrained-film",
            style_config={"positive_prompt": "生活化爱情电影摄影"},
            director_profile=profile,
        ),
        created_at=1,
        updated_at=1,
    )
    pipeline = ComicGenPipeline.__new__(ComicGenPipeline)
    pipeline._save_lock = RLock()
    pipeline._save_data = Mock()
    pipeline.series_store = {}
    pipeline.scripts = {script.id: script}
    pipeline.resolve_episode_assets = Mock(return_value={
        "characters": [character], "scenes": script.scenes, "props": [prop],
    })
    pipeline.script_processor = Mock()
    return pipeline, script


def raw_shot(**overrides):
    return {
        "title": "双人跟拍",
        "visual_intent": "两人从电影院门口进入画面，入口灯箱形成视觉落点。",
        "director_effect": "先建立轻松亲密，再让明亮入口带出短暂的不安。",
        "performance_action": "两人轻松交谈，沈夏短暂看向周涵并微笑。",
        "action_physics": "周涵牵住沈夏的右手，两人同速向前走，衣袖随步伐摆动。",
        "shot_size": "中景",
        "camera_angle": "平视机位",
        "composition": "两人位于画面中央偏右，入口留在左后方。",
        "camera_movement": "稳定器缓慢向前跟拍。",
        "lighting": {
            "key_source": "入口左上方灯箱从侧前方照亮人物。",
            "color_tone": "室内暖色与室外冷色相接。",
            "contrast": "人物面部柔和明亮，背景入口略暗。",
            "practical_sources": ["电影院灯箱"],
        },
        "duration_seconds": 4,
        "dialogue": [],
        "ambient_sound": "门厅人声、检票提示音和轻微脚步声。",
        "character_ids": ["shen-xia-young"],
        "prop_ids": ["ticket"],
        **overrides,
    }


def raw_scene(**overrides):
    return {
        "scene_ref": "场景 6 电影院 日 内",
        "heading": "电影院入口",
        "location": "电影院入口",
        "time_anchor": "日间",
        "environment_atmosphere": "入口人流缓慢经过，灯箱和售票窗口呈现日常热闹感。",
        "prop_ids": ["ticket"],
        "unresolved_questions": [],
        "beats": [{
            "title": "并肩进场",
            "dramatic_purpose": "用自然的身体距离建立情侣关系。",
            "emotional_change": "亲密状态保持轻松稳定。",
            "story_event_ids": ["event-cinema"],
            "shots": [raw_shot()],
        }],
        **overrides,
    }


def valid_chunk(scene=None):
    return {"scenes": [scene or raw_scene()], "unresolved_questions": []}


def make_plan(pipeline):
    lineage = pipeline.director_shooting_plan_lineage("film")
    chunk = split_director_source(
        pipeline.scripts["film"].original_text,
        direct_max_chars=4500,
        target_chars=4000,
        max_chars=4500,
    )[0]
    scene = raw_scene()
    scene.update({
        "scene_id": "scene-cinema",
        "order": 0,
        "source_chunk_refs": [chunk["source_ref"]],
        "beats": [{
            **scene["beats"][0],
            "beat_id": "beat-entry",
            "order": 0,
            "shots": [{**raw_shot(), "shot_id": "shot-entry", "order": 0}],
        }],
    })
    return DirectorShootingPlan(**lineage, scenes=[scene], generated_at=10)


def test_plan_generation_excludes_unimported_personal_library_candidates():
    from src.apps.comic_gen.models import GlobalAssetLibrary

    pipeline, script = make_pipeline()
    del pipeline.resolve_episode_assets  # Exercise real membership resolution.
    script.owner_profile_id = 'owner'
    pipeline.library_store = GlobalAssetLibrary(characters=[
        Character(id='library-only', name='Other', description='PRIVATE CANDIDATE', owner_profile_id='owner')])
    pipeline.script_processor.plan_director_shooting_chunk.return_value = valid_chunk()
    pipeline.preview_director_shooting_plan(script.id)
    entities = pipeline.script_processor.plan_director_shooting_chunk.call_args.args[1]
    assert [item['id'] for item in entities['characters']] == ['shen-xia-young']
    assert 'PRIVATE CANDIDATE' not in str(entities)


@pytest.mark.parametrize('library_owner,retired,expected_import', [
    ('owner', False, True), ('other', False, False), ('owner', True, False),
])
def test_explicit_plan_sync_materializes_only_owned_confirmed_library_references(
        library_owner, retired, expected_import):
    from src.apps.comic_gen.models import GlobalAssetLibrary, ImageVariant

    pipeline, script = make_pipeline()
    del pipeline.resolve_episode_assets
    script.owner_profile_id = 'owner'
    library_character = script.characters.pop()
    library_character.owner_profile_id = library_owner
    library_character.reference_sheet.image_variants = [ImageVariant(id='selected', url='portrait.png')]
    library_character.reference_sheet.selected_image_id = 'selected'
    pipeline.library_store = GlobalAssetLibrary(characters=[library_character,
        Character(id='not-referenced', name=library_character.name, description='Same name', owner_profile_id='owner')])
    plan = make_plan(pipeline)
    pipeline.save_director_shooting_plan_draft(script.id, 1, 0, plan)
    pipeline.apply_director_shooting_plan(script.id, plan, 0, 1)
    if retired:
        script.retired_plan_asset_ids['character'] = [library_character.id]
    script.frames[0].character_ids = [library_character.id]
    before_frames = [frame.model_dump() for frame in script.frames]
    confirmed = script.director_shooting_plan_revisions[-1].model_dump()
    before_library = pipeline.library_store.model_dump()

    pipeline.sync_episode_assets_from_shooting_plan(script.id)
    pipeline.sync_episode_assets_from_shooting_plan(script.id)

    assert [item.id for item in script.characters] == ([library_character.id] if expected_import else [])
    if expected_import:
        assert script.characters[0] is not library_character
        assert script.characters[0].reference_sheet.selected_image_id == 'selected'
        assert not pipeline._shot_asset_visual_context(script, script.frames[0],
            pipeline.resolve_project_assets(script))[1]
    assert [frame.model_dump() for frame in script.frames] == before_frames
    assert script.director_shooting_plan_revisions[-1].model_dump() == confirmed
    assert pipeline.library_store.model_dump() == before_library


def test_plan_contract_is_strict_and_requires_contiguous_order_values():
    with pytest.raises(ValidationError, match="contiguous zero-based"):
        DirectorPlanBeat(
            beat_id="beat",
            order=0,
            shots=[DirectorPlanShot(shot_id="shot", order=1)],
        )
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        DirectorPlanLighting(key_source="window", surprise="ignored?")


def test_shooting_plan_carries_crowd_instances_and_validates_series_roster():
    pipeline, script = make_pipeline()
    script.series_id = "series"
    pipeline.series_store["series"] = Series(
        id="series", title="青溪镇", created_at=1, updated_at=1,
        extra_roster=[ExtraRosterEntry(extra_id="townspeople", label="市井百姓", kind="extra_template")],
    )
    plan = make_plan(pipeline)
    plan.scenes[0].beats[0].shots[0].crowd_instances = [
        ExtraShotInstance(template_id="townspeople", layer="far", motion="沿街通行")
    ]

    validated = pipeline._validate_director_shooting_plan(script, plan)

    assert validated.scenes[0].beats[0].shots[0].crowd_instances[0].template_id == "townspeople"

    plan.scenes[0].beats[0].shots[0].crowd_instances = [
        ExtraShotInstance(template_id="missing-crowd", layer="far")
    ]
    with pytest.raises(ValueError, match="missing crowd asset"):
        pipeline._validate_director_shooting_plan(script, plan)


def test_saved_plan_scene_asset_id_survives_project_reload(tmp_path):
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].scene_asset_id = "cinema"
    script.director_shooting_plan_revisions = []
    script.director_shooting_plan_draft = plan
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({"film": script.model_dump()}, ensure_ascii=False))
    pipeline.data_file = str(path)

    loaded = pipeline._load_data()

    assert loaded["film"].director_shooting_plan_draft.scenes[0].scene_asset_id == "cinema"


def test_invalid_project_does_not_hide_other_projects(tmp_path):
    pipeline, script = make_pipeline()
    path = tmp_path / "projects.json"
    path.write_text(json.dumps({"film": script.model_dump(), "invalid": {"unexpected": True}}, ensure_ascii=False))
    pipeline.data_file = str(path)

    loaded = pipeline._load_data()

    assert list(loaded) == ["film"]
    pipeline.scripts = loaded
    pipeline._save_data()
    assert json.loads(path.read_text())["invalid"] == {"unexpected": True}


def test_malformed_project_store_cannot_be_overwritten(tmp_path):
    pipeline, _ = make_pipeline()
    path = tmp_path / "projects.json"
    path.write_text("{broken")
    pipeline.data_file = str(path)

    assert pipeline._load_data() == {}
    pipeline._save_data()
    assert path.read_text() == "{broken"


def test_llm_accepts_missing_visual_atoms_for_downstream_editing():
    processor = ScriptProcessor.__new__(ScriptProcessor)
    processor.llm = Mock(is_configured=True)
    incomplete = valid_chunk()
    del incomplete["scenes"][0]["beats"][0]["shots"][0]["action_physics"]
    processor.llm.chat.side_effect = [
        json.dumps(incomplete, ensure_ascii=False),
        json.dumps(valid_chunk(), ensure_ascii=False),
    ]

    result = processor._plan_director_shooting_beat(
        "场景 6 电影院 日 内\n两人牵手走向入口。",
        {"characters": [{"id": "shen-xia-young", "name": "沈夏（大学）"}], "props": []},
        {"story_map": story_map().model_dump()},
        {"style": "生活化电影"},
        source_ref="source:chars-0-20",
    )

    assert result["scenes"][0]["beats"][0]["shots"][0]["action_physics"] == ""
    assert processor.llm.chat.call_count == 1
    assert processor.llm.chat.call_args.kwargs["stream"] is True


@pytest.mark.parametrize(
    ("response", "category", "reason"),
    [
        ('{"scenes": [', "invalid_json", "JSON 格式错误"),
        ('{"scenes": []}', "contract_violation", "必须返回至少一个 scene"),
    ],
)
def test_shooting_plan_reports_bounded_model_contract_failure(response, category, reason):
    processor = ScriptProcessor.__new__(ScriptProcessor)
    processor.llm = Mock(is_configured=True)
    processor.llm.chat.return_value = response

    with pytest.raises(DirectorShootingChunkError) as failure:
        processor._plan_director_shooting_beat("场景原文", {}, {}, {})

    assert failure.value.category == category
    assert reason in failure.value.public_reason
    assert response not in failure.value.public_reason
    assert processor.llm.chat.call_count == 2


@pytest.mark.parametrize('lighting,reason', [
    ('左侧暖光', '必须是 JSON 对象'),
    (['左侧暖光'], '必须是 JSON 对象'),
    ({'direction': '左侧', 'color_temp': 'warm'}, '存在未知字段'),
])
def test_lighting_retry_identifies_invalid_shape_and_provides_canonical_schema(lighting, reason):
    processor = ScriptProcessor.__new__(ScriptProcessor)
    processor.llm = Mock(is_configured=True)
    invalid = valid_chunk()
    invalid['scenes'][0]['beats'][0]['shots'][0]['lighting'] = lighting
    processor.llm.chat.side_effect = [json.dumps(invalid), json.dumps(valid_chunk())]

    result = processor._plan_director_shooting_beat('场景原文', {}, {'story_map': story_map().model_dump()}, {})
    assert result == valid_chunk()
    prompt = processor.llm.chat.call_args.kwargs['messages'][0]['content']
    assert reason in prompt
    schema = json.loads(prompt.split('<shot_output_contract>')[1].split('</shot_output_contract>')[0])['$defs']['DirectorPlanLighting']
    assert schema['additionalProperties'] is False
    assert set(schema['properties']) == {'key_source', 'color_tone', 'contrast', 'practical_sources'}
    assert schema['properties']['practical_sources']['type'] == 'array'
    assert 'lighting 必须是对象' in prompt


def test_shooting_plan_accepts_provider_commentary_but_retries_unknown_shot_field():
    processor = ScriptProcessor.__new__(ScriptProcessor)
    processor.llm = Mock(is_configured=True)
    invalid = valid_chunk()
    invalid['scenes'][0]['beats'][0]['shots'][0]['performance_change'] = '靠近'
    prefix = '（已激活逆向学习中---）方案\n\n'
    processor.llm.chat.side_effect = [prefix + json.dumps(invalid), prefix + json.dumps(valid_chunk())]
    assert processor._plan_director_shooting_beat('场景原文', {}, {'story_map': story_map().model_dump()}, {}) == valid_chunk()
    prompt = processor.llm.chat.call_args.kwargs['messages'][0]['content']
    assert 'performance_change: 存在未知字段' in prompt


@pytest.mark.parametrize('response', [
    '方案\n' + json.dumps(valid_chunk())[:-1],
    json.dumps(valid_chunk()) + json.dumps(valid_chunk()),
], ids=['truncated', 'multiple-results'])
def test_shooting_plan_keeps_incomplete_and_multiple_json_invalid(response):
    processor = ScriptProcessor.__new__(ScriptProcessor)
    processor.llm = Mock(is_configured=True)
    processor.llm.chat.return_value = response
    with pytest.raises(DirectorShootingChunkError) as exc:
        processor._plan_director_shooting_beat('场景原文', {}, {'story_map': story_map().model_dump()}, {})
    assert exc.value.category == 'invalid_json'


def test_shooting_plan_passes_selected_polish_model_to_llm():
    processor = ScriptProcessor.__new__(ScriptProcessor)
    processor.llm = Mock(is_configured=True)
    processor.llm.chat.return_value = json.dumps(valid_chunk(), ensure_ascii=False)

    processor._plan_director_shooting_beat(
        "场景 6 电影院 日 内\n两人牵手走向入口。",
        {"characters": [], "props": []},
        {"story_map": story_map().model_dump()},
        {},
        model="deepseek-v4.1-flash-peak",
    )

    assert processor.llm.chat.call_args.kwargs["model"] == "deepseek-v4.1-flash-peak"


def test_shooting_plan_prompt_turns_confirmed_region_into_optional_visual_anchor():
    processor = ScriptProcessor.__new__(ScriptProcessor)
    processor.llm = Mock(is_configured=True)
    processor.llm.chat.return_value = json.dumps(valid_chunk(), ensure_ascii=False)

    processor._plan_director_shooting_beat(
        "大学宿舍里，两人讨论毕业去向。",
        {"characters": [], "props": []},
        {
            "story_map": story_map().model_dump(),
            "execution_summary": "SETTING: 学校所在地为西安。",
            "setting": {"locations": "西安"},
        },
        {"style": "生活化电影"},
        source_ref="source:chars-0-20",
    )

    prompt = processor.llm.chat.call_args.kwargs["messages"][0]["content"]
    assert "可选导演视觉锚点" in prompt
    assert "不得伪装成已发生的剧本事实" in prompt
    assert "unresolved_questions" in prompt
    assert '<stage_preset name="shooting-plan-handoff">' in prompt
    assert "视觉风格摘要约束镜头的可见表达" in prompt


def test_shooting_plan_prompt_receives_director_daylight_and_lighting_cues():
    processor = ScriptProcessor.__new__(ScriptProcessor)
    processor.llm = Mock(is_configured=True)
    processor.llm.chat.return_value = json.dumps(valid_chunk(), ensure_ascii=False)
    profile = DirectorProfile(story_map=story_map(), scene_summaries=[{
        "scene_ref": "第一集·青溪镇长街",
        "summary": "苏砚走向粮铺",
        "location": "青溪镇青石板长街",
        "time_anchor": "第一集连续行进",
        "daylight_phase": "黄昏",
        "lighting_cues": "夕阳从街西侧照入",
    }])

    processor._plan_director_shooting_beat(
        "黄昏的青溪镇街道，苏砚走向粮铺。",
        {"characters": [], "props": []},
        profile.model_dump(),
        {"style": "写实"},
        source_ref="source:chars-0-20",
    )

    prompt = processor.llm.chat.call_args.kwargs["messages"][0]["content"]
    confirmed = prompt.split("<confirmed_director_profile>", 1)[1].split(
        "</confirmed_director_profile>", 1
    )[0]
    scene = json.loads(confirmed)["scene_summaries"][0]
    assert scene["daylight_phase"] == "黄昏"
    assert scene["lighting_cues"] == "夕阳从街西侧照入"
    assert "不得无理由变成白天或夜晚" in prompt
    assert "不按相似地点名或“黄昏”等词猜测关联" in prompt


def test_plan_lineage_ignores_style_changes_but_rejects_director_changes_and_unknown_references():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)

    original_style_hash = plan.effective_style_hash
    script.art_direction.style_config["visual_language"] = "日系写实"
    current_lineage = pipeline.director_shooting_plan_lineage("film")
    assert current_lineage["effective_style_hash"] != original_style_hash
    accepted_after_style_change = pipeline._validate_director_shooting_plan(script, plan)
    assert accepted_after_style_change.effective_style_hash == original_style_hash

    profile = script.art_direction.director_profile
    profile.content_hash = "director-hash-v4"
    with pytest.raises(ValueError, match="lineage is stale: director_profile_hash"):
        pipeline._validate_director_shooting_plan(script, plan)

    profile.content_hash = "director-hash-v3"
    invalid = plan.model_dump()
    invalid["scenes"][0]["beats"][0]["story_event_ids"] = ["unknown-event"]
    with pytest.raises(ValueError, match="unknown Director story events"):
        pipeline._validate_director_shooting_plan(script, invalid)

    invalid = plan.model_dump()
    invalid["scenes"][0]["beats"][0]["shots"][0]["prop_ids"] = ["unknown-prop"]
    accepted = pipeline._validate_director_shooting_plan(script, invalid)
    assert accepted.scenes[0].beats[0].shots[0].prop_ids == ["unknown-prop"]


def test_storyboard_character_features_preserve_selected_media(monkeypatch):
    from types import SimpleNamespace

    pipeline, _ = make_pipeline()
    variant = SimpleNamespace(id='look-1', media_id='image-1')
    character = SimpleNamespace(id='person', name='Lead', character_design={
        'design_revisions': [{'revision': 1, 'design': {
            'identity': {'features': {'hair': 'black'}},
            'look': {'features': {'clothing': 'red'}},
        }}],
    })
    monkeypatch.setattr(type(pipeline), '_selected_asset_variant_id', staticmethod(lambda asset, kind: variant.id))
    monkeypatch.setattr(type(pipeline), '_asset_image_variants', staticmethod(lambda asset, kind: [variant]))
    item, = pipeline._storyboard_asset_library_context({'characters': [character], 'scenes': [], 'props': []})
    assert item['selected_variant'] == {'variant_id': 'look-1', 'media_id': 'image-1'}
    assert item['visual_baseline']['look']['clothing'] == 'red'


def test_confirmed_plan_survives_source_update():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    pipeline.save_director_shooting_plan_draft('film', 1, 0, plan)
    pipeline.apply_director_shooting_plan('film', plan, 0, 1)
    snapshot = script.director_shooting_plan_revisions[-1].model_dump()
    script.source_revision = 2
    script.original_text += ' 新增一段对白。'
    assert pipeline.director_shooting_plan_lineage('film')['source_revision'] == 2
    workflow = pipeline.storyboard_workflow_lineage('film', script.original_text, mode='plan')
    assert workflow.shooting_plan_revision == 1
    pipeline.restore_director_shooting_plan_revision('film', 1, script.director_shooting_plan_draft_revision)
    assert script.director_shooting_plan_draft.source_revision == 1
    assert script.director_shooting_plan_revisions[-1].model_dump() == snapshot


def test_save_confirm_revision_and_restore_do_not_mutate_storyboard_frames():
    pipeline, script = make_pipeline()
    original_frames = [frame.model_dump() for frame in script.frames]
    plan = make_plan(pipeline)

    saved = pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    assert saved.director_shooting_plan_draft_revision == 1
    confirmed = pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    assert confirmed.director_shooting_plan_revisions[-1].revision == 1
    assert confirmed.frames[0].model_dump() == original_frames[0]
    edited = plan.model_dump()
    edited["scenes"][0]["beats"][0]["shots"][0]["visual_intent"] = "画面改为从入口右侧观察两人。"
    pipeline.save_director_shooting_plan_draft("film", 1, 1, edited)
    restored = pipeline.restore_director_shooting_plan_revision("film", 1, 2)
    assert restored.director_shooting_plan_draft_revision == 3
    assert restored.director_shooting_plan_draft.scenes[0].beats[0].shots[0].visual_intent == plan.scenes[0].beats[0].shots[0].visual_intent
    assert restored.director_shooting_plan_draft.scenes[0].beats[0].shots[0].director_effect == plan.scenes[0].beats[0].shots[0].director_effect
    assert restored.frames[0].model_dump() == original_frames[0]


def test_confirmed_plan_projects_scene_shot_character_and_prop_context():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].continuity_in = "They enter from the street together."
    plan.scenes[0].continuity_out = "They cross the lobby toward the ticket window."
    plan.scenes[0].beats[0].shots[0].cast_bindings = [DirectorPlanCastBinding(**{
        "person_id": "shen-xia-young",
        "era_variant_id": "era-campus",
        "scene_look_id": "look-winter-outdoor",
        "continuity_state": {"coat": "white down jacket"},
        "binding_status": "confirmed",
    })]
    plan.scenes[0].beats[0].shots[0].scene_binding = DirectorPlanSceneBinding(**{
        "scene_asset_id": "cinema",
        "interior_exterior": "exterior",
        "time_of_day": "day",
        "season": "winter",
        "weather": "overcast",
        "binding_status": "confirmed",
    })
    plan.scenes[0].beats[0].shots[0].prop_bindings = [DirectorPlanPropBinding(**{
        "prop_id": "ticket", "state": "held", "binding_status": "confirmed",
    })]
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    context = pipeline.project_episode_visual_context("film")
    assert context.scenes[0].continuity_in == plan.scenes[0].continuity_in
    assert context.scenes[0].continuity_out == plan.scenes[0].continuity_out
    assert context.scenes[0].season == "winter"
    assert context.characters[0].scene_look_id == "look-winter-outdoor"
    assert context.characters[0].shot_ids == [plan.scenes[0].beats[0].shots[0].shot_id]
    assert context.props[0].state == "held"
    assert context.shots[0].shot_size == plan.scenes[0].beats[0].shots[0].shot_size
    assert context.shots[0].performance_action == plan.scenes[0].beats[0].shots[0].performance_action
    assert context.shots[0].action_physics == plan.scenes[0].beats[0].shots[0].action_physics
    assert context.shots[0].ambient_sound == plan.scenes[0].beats[0].shots[0].ambient_sound
    scene_design = {"design_draft": {"visual_notes": "电影院入口", "shot_only_content": ["两人牵手"]},
                    "design_revisions": []}
    script.scenes[0].asset_design = scene_design
    result = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert len(result["new_bindings"]) == 3
    assert script.episode_visual_context is not None
    assert script.scenes[0].asset_design == scene_design


def test_unbound_plan_scene_id_does_not_resolve_as_scene_asset():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].scene_id = "cinema"  # Collides with an existing Scene asset ID.
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    revision = script.director_shooting_plan_revisions[-1]
    script.episode_asset_bindings = [EpisodeAssetBinding(
        asset_type="scene", asset_id="cinema", scene_ids=["cinema"],
        source_plan_revision=revision.revision, source_plan_hash=revision.content_hash,
        status="accepted",
    )]

    result = pipeline.sync_episode_assets_from_shooting_plan("film")

    assert not any(item["asset_type"] == "scene" and item["status"] != "stale"
                   for item in result["bindings"])
    assert [(item["asset_id"], item["status"]) for item in result["stale_bindings"]] == [
        ("cinema", "stale")]
    assert {item["scene_id"] for item in result["unresolved_bindings"]
            if item.get("reason") == "scene_asset_unbound"} == {"cinema"}
    assert pipeline._episode_asset_context_prompt(script, "scene", "cinema") == ""


def test_distinct_shot_scene_bindings_are_synced_and_visible_to_storyboard():
    from src.apps.comic_gen.models import Scene

    pipeline, script = make_pipeline()
    room = Scene(id="room", name="室内", description="室内")
    script.scenes.append(room)
    pipeline.resolve_episode_assets.return_value["scenes"].append(room)
    plan = make_plan(pipeline)
    first = plan.scenes[0].beats[0].shots[0]
    first.scene_binding = DirectorPlanSceneBinding(scene_asset_id="cinema")
    second = first.model_copy(deep=True)
    second.shot_id = "shot-room"
    second.order = 1
    second.scene_binding = DirectorPlanSceneBinding(scene_asset_id="room")
    plan.scenes[0].beats[0].shots.append(second)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    result = pipeline.sync_episode_assets_from_shooting_plan("film")

    scenes = {item["asset_id"]: item for item in result["bindings"]
              if item["asset_type"] == "scene" and item["status"] != "stale"}
    assert {asset_id: item["shot_ids"] for asset_id, item in scenes.items()} == {
        "cinema": ["shot-entry"], "room": ["shot-room"]}
    assert [(item["shot_id"], item["scene_asset_id"])
            for item in result["context"]["shots"]] == [
                ("shot-entry", "cinema"), ("shot-room", "room")]
    assert pipeline._episode_asset_context_prompt(script, "scene", "room")


def test_unbound_shot_scene_remains_visible_beside_bound_shot():
    pipeline, _ = make_pipeline()
    plan = make_plan(pipeline)
    first = plan.scenes[0].beats[0].shots[0]
    first.scene_binding = DirectorPlanSceneBinding(scene_asset_id="cinema")
    second = first.model_copy(deep=True)
    second.shot_id = "shot-unbound"
    second.order = 1
    second.scene_binding = None
    plan.scenes[0].beats[0].shots.append(second)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    result = pipeline.sync_episode_assets_from_shooting_plan("film")

    assert [(item["asset_id"], item["shot_ids"]) for item in result["bindings"]
            if item["asset_type"] == "scene"] == [("cinema", ["shot-entry"])]
    assert [(item["scene_id"], item.get("shot_id")) for item in result["unresolved_bindings"]
            if item.get("reason") == "scene_asset_unbound"] == [
                ("scene-cinema", "shot-unbound")]


def test_unbound_plan_scene_can_bind_existing_asset_without_mutating_confirmed_plan():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    before = script.director_shooting_plan_revisions[-1].model_dump()
    script.episode_scene_asset_replacements["cinema"] = "other-scene"

    result = pipeline.bind_episode_plan_scene("film", "scene-cinema", None, "cinema", 1)

    assert result["context"]["scenes"][0]["scene_asset_id"] == "cinema"
    assert result["context"]["shots"][0]["scene_asset_id"] == "cinema"
    assert not any(item.get("reason") == "scene_asset_unbound" for item in result["unresolved_bindings"])
    assert script.director_shooting_plan_revisions[-1].model_dump() == before
    assert Script.model_validate(script.model_dump()).episode_plan_scene_asset_bindings == {
        "scene:scene-cinema": "cinema"}
    assert pipeline.sync_episode_assets_from_shooting_plan("film")["context"]["shots"][0]["scene_asset_id"] == "cinema"


def test_unbound_plan_shot_binding_is_scoped_to_one_shot_and_rejects_stale_revision():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    first = plan.scenes[0].beats[0].shots[0]
    second = first.model_copy(deep=True)
    second.shot_id = "shot-second"
    second.order = 1
    plan.scenes[0].beats[0].shots.append(second)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    result = pipeline.bind_episode_plan_scene("film", "scene-cinema", "shot-second", "cinema", 1)

    assert [item["scene_asset_id"] for item in result["context"]["shots"]] == [None, "cinema"]
    assert [(item["scene_id"], item.get("shot_id")) for item in result["unresolved_bindings"]
            if item.get("reason") == "scene_asset_unbound"] == [("scene-cinema", "shot-entry")]
    with pytest.raises(ValueError, match="revision changed"):
        pipeline.bind_episode_plan_scene("film", "scene-cinema", "shot-second", "cinema", 0)
    with pytest.raises(ValueError, match="not in the confirmed shooting plan"):
        pipeline.bind_episode_plan_scene("film", "scene-cinema", "unknown", "cinema", 1)


def test_plan_scene_picker_rejects_existing_plan_asset_id():
    pipeline, _ = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].scene_asset_id = "cinema"
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    with pytest.raises(ValueError, match="already has a plan asset ID"):
        pipeline.bind_episode_plan_scene("film", "scene-cinema", None, "cinema", 1)


def test_reextracted_scene_and_prop_require_explicit_plan_rebinding():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].scene_asset_id = "cinema"
    plan.scenes[0].prop_ids = ["ticket"]
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    fresh_scene = Scene(id="new-cinema", name="电影院入口", description="重新提炼")
    fresh_prop = Prop(id="new-ticket", name="电影票", description="重新提炼")
    extracted = Script(id="draft", title=script.title, original_text=script.original_text,
                       created_at=2, updated_at=2, scenes=[fresh_scene], props=[fresh_prop])
    pipeline.script_processor._create_script_from_data.return_value = extracted
    pipeline._extraction_cache = {}
    pipeline.reparse_project("film", script.original_text, {
        "characters": [], "scenes": [{"name": "电影院入口"}],
        "props": [{"name": "电影票"}],
    })
    pipeline.resolve_episode_assets.return_value = {
        "characters": [], "scenes": [fresh_scene], "props": [fresh_prop],
    }

    pending = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert {item["asset_id"] for item in pending["unresolved_bindings"]
            if item.get("asset_id")} == {"cinema", "ticket"}
    assert [item.id for item in pipeline.scripts["film"].scenes] == ["new-cinema"]
    assert [item.id for item in pipeline.scripts["film"].props] == ["new-ticket"]

    pipeline.bind_episode_plan_asset("film", "scene", ["cinema"], "new-cinema", 1)
    resolved = pipeline.bind_episode_plan_asset("film", "prop", ["ticket"], "new-ticket", 1)
    assert not [item for item in resolved["unresolved_bindings"]
                if item["asset_type"] in {"scene", "prop"}]
    assert resolved["context"]["scenes"][0]["scene_asset_id"] == "new-cinema"
    assert resolved["context"]["props"][0]["prop_id"] == "new-ticket"


def test_unreasoned_shot_lighting_inherits_place_time_baseline_without_conflict_check():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    first = plan.scenes[0]
    first.place_continuity_id = "place-street"
    first.time_continuity_id = "time-dusk"
    first.beats[0].shots[0].lighting = DirectorPlanLighting()
    second = first.model_copy(deep=True)
    second.scene_id = "scene-shop-front"
    second.order = 1
    second.location = "粮铺门前"
    second.beats[0].beat_id = "beat-shop"
    second.beats[0].shots[0].shot_id = "shot-shop"
    plan.scenes.append(second)

    with pytest.raises(ValueError, match="no reviewed place/time lighting baseline"):
        pipeline._validate_director_shooting_plan_for_confirmation(plan)

    plan.lighting_baselines = [DirectorPlanLightingBaseline(
        place_continuity_id="place-street", time_continuity_id="time-dusk",
        story_time="同一段黄昏", daylight_phase="落日前", weather="晴",
        shadow_direction="向东", lighting=DirectorPlanLighting(
            key_source="西侧夕阳", color_tone="暖金", contrast="中等",
            practical_sources=[]))]
    second.beats[0].shots[0].lighting.color_tone = "冷蓝"
    pipeline._validate_director_shooting_plan_for_confirmation(plan)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    restored = Script.model_validate(script.model_dump()).director_shooting_plan_revisions[-1].plan
    assert restored.lighting_baselines[0].shadow_direction == "向东"
    assert restored.scenes[1].beats[0].shots[0].lighting.color_tone == ""
    context = pipeline.project_episode_visual_context("film")
    assert context.lighting_baselines[0].daylight_phase == "落日前"
    assert {item.place_continuity_id for item in context.scenes} == {"place-street"}
    assert {item.time_continuity_id for item in context.shots} == {"time-dusk"}
    assert context.shots[0].lighting["key_source"] == "西侧夕阳"
    assert context.shots[0].lighting["shadow_direction"] == "向东"
    assert context.shots[1].lighting["color_tone"] == "暖金"
    assert context.shots[1].lighting_override_reason == ""


def test_visual_projection_scopes_light_by_place_and_story_time():
    pipeline, _ = make_pipeline()
    plan = make_plan(pipeline)
    base_scene = plan.scenes[0]
    base_scene.place_continuity_id = "street"
    base_scene.time_continuity_id = "dusk"
    base_scene.beats[0].shots[0].lighting = DirectorPlanLighting()

    def next_scene(scene_id, shot_id, order, place_id, time_id):
        scene = base_scene.model_copy(deep=True)
        scene.scene_id = scene_id
        scene.order = order
        scene.place_continuity_id = place_id
        scene.time_continuity_id = time_id
        scene.beats[0].beat_id = f"beat-{scene_id}"
        scene.beats[0].shots[0].shot_id = shot_id
        return scene

    shade = next_scene("tree-shade", "shot-shade", 1, "street", "dusk")
    shade.location = "长街梧桐树下"
    shade.beats[0].shots[0].lighting = DirectorPlanLighting(key_source="树冠遮挡人物头顶直射光")
    shade.beats[0].shots[0].lighting_override_selected = True
    shade.beats[0].shots[0].lighting_override_reason = "树荫局部遮挡，街面仍有夕阳"
    other_street = next_scene("other-street", "shot-other", 2, "other-street", "dusk")
    other_street.location = "邻街"
    later = next_scene("street-night", "shot-night", 3, "street", "night")
    later.location = "长街"
    plan.scenes.extend([shade, other_street, later])
    plan.lighting_baselines = [
        DirectorPlanLightingBaseline(
            place_continuity_id=place, time_continuity_id=story_time,
            story_time=story_time, shadow_direction=shadow,
            lighting=DirectorPlanLighting(key_source=light, color_tone=tone),
        )
        for place, story_time, shadow, light, tone in [
            ("street", "dusk", "向东", "西侧低位夕阳", "暖金"),
            ("other-street", "dusk", "向东", "邻街西侧夕阳", "暖金"),
            ("street", "night", "无日影", "街边灯笼", "暖黄"),
        ]
    ]

    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    projected = pipeline.project_episode_visual_context("film")
    shots = {shot.shot_id: shot for shot in projected.shots}

    assert shots["shot-entry"].lighting["key_source"] == "西侧低位夕阳"
    assert shots["shot-shade"].lighting["key_source"] == "树冠遮挡人物头顶直射光"
    assert shots["shot-shade"].lighting["shadow_direction"] == "向东"
    assert shots["shot-shade"].lighting_override_reason == "树荫局部遮挡，街面仍有夕阳"
    assert shots["shot-other"].time_continuity_id == "dusk"
    assert shots["shot-other"].lighting["key_source"] == "邻街西侧夕阳"
    assert shots["shot-night"].place_continuity_id == "street"
    assert shots["shot-night"].lighting["key_source"] == "街边灯笼"


def test_generated_continuity_ids_create_reviewable_baseline_without_name_matching():
    pipeline, _ = make_pipeline()
    first = raw_scene(place_continuity_id="place-street", time_continuity_id="time-dusk")
    second = raw_scene(place_continuity_id="place-street", time_continuity_id="time-dusk")
    second["scene_ref"] = "粮铺门前"
    second["location"] = "粮铺门前"
    second["beats"][0]["shots"][0]["lighting"]["key_source"] = "同一夕阳从门廊侧面照入"
    pipeline.script_processor.plan_director_shooting_chunk.return_value = {
        "scenes": [first, second], "unresolved_questions": [],
    }

    proposal = pipeline.preview_director_shooting_plan("film")

    assert len(proposal.lighting_baselines) == 1
    assert proposal.lighting_baselines[0].place_continuity_id == "place-street"
    assert [item.time_continuity_id for item in proposal.scenes] == ["time-dusk", "time-dusk"]
    assert proposal.lighting_baselines[0].lighting.key_source == raw_shot()["lighting"]["key_source"]
    assert proposal.scenes[1].beats[0].shots[0].lighting.key_source == ""
    pipeline._validate_director_shooting_plan_for_confirmation(proposal)


def test_orphan_continuity_id_is_recorded_and_does_not_block_confirmation():
    pipeline, script = make_pipeline()
    raw = raw_scene(time_continuity_id="time-day")
    pipeline.script_processor.plan_director_shooting_chunk.return_value = {
        "scenes": [raw], "unresolved_questions": [],
    }

    proposal = pipeline.preview_director_shooting_plan("film")
    assert proposal.scenes[0].place_continuity_id is None
    assert proposal.scenes[0].time_continuity_id is None
    assert "time-day" in " ".join(proposal.scenes[0].unresolved_questions)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, proposal)
    pipeline.apply_director_shooting_plan("film", proposal, 0, 1)
    assert script.director_shooting_plan_revisions[-1].plan.scenes[0].time_continuity_id is None


def test_saved_legacy_orphan_continuity_id_can_be_confirmed():
    pipeline, script = make_pipeline()
    legacy = make_plan(pipeline)
    legacy.scenes[0].time_continuity_id = "time-day"
    script.director_shooting_plan_draft = legacy.model_copy(deep=True)
    script.director_shooting_plan_draft_revision = 1

    pipeline.apply_director_shooting_plan("film", legacy, 0, 1)

    confirmed = script.director_shooting_plan_revisions[-1].plan.scenes[0]
    assert confirmed.place_continuity_id is None
    assert confirmed.time_continuity_id is None
    assert "time-day" in " ".join(confirmed.unresolved_questions)


def test_model_cannot_select_independent_lighting_but_user_override_survives():
    pipeline, _ = make_pipeline()
    first = raw_scene(place_continuity_id="place-street", time_continuity_id="time-dusk")
    second = raw_scene(place_continuity_id="place-street", time_continuity_id="time-dusk")
    second["scene_ref"] = "粮铺门前"
    second["beats"][0]["shots"][0]["lighting"]["key_source"] = "粮铺灯照亮人物正面"
    second["beats"][0]["shots"][0]["lighting_override_reason"] = "人物走入粮铺灯光范围"
    pipeline.script_processor.plan_director_shooting_chunk.return_value = {
        "scenes": [first, second], "unresolved_questions": [],
    }

    proposal = pipeline.preview_director_shooting_plan("film")
    shot = proposal.scenes[1].beats[0].shots[0]
    assert shot.lighting.key_source == ""
    assert shot.lighting_override_reason == ""
    assert not shot.lighting_override_selected
    pipeline._validate_director_shooting_plan_for_confirmation(proposal)

    shot.lighting.key_source = "粮铺灯照亮人物正面"
    shot.lighting_override_reason = "人物走入粮铺灯光范围"
    shot.lighting_override_selected = True
    pipeline.save_director_shooting_plan_draft("film", 1, 0, proposal)
    pipeline.apply_director_shooting_plan("film", proposal, 0, 1)
    context = pipeline.project_episode_visual_context("film")
    assert context.shots[0].lighting["key_source"] == raw_shot()["lighting"]["key_source"]
    assert context.shots[1].lighting["key_source"] == "粮铺灯照亮人物正面"
    assert context.shots[1].lighting_override_reason == "人物走入粮铺灯光范围"


def test_asset_sync_marks_changed_and_stale_bindings_without_overwriting_selection():
    pipeline, _ = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].scene_asset_id = "cinema"
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    first = pipeline.sync_episode_assets_from_shooting_plan("film")
    pipeline.scripts["film"].episode_asset_bindings[0].selected_variant_id = "variant-kept"
    plan.scenes[0].time_anchor = "夜间"
    pipeline.save_director_shooting_plan_draft("film", 1, 1, plan)
    pipeline.apply_director_shooting_plan("film", plan, 1, 2)
    second = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert second["changed_bindings"]
    assert any(item["selected_variant_id"] == "variant-kept" for item in second["changed_bindings"])
    assert not second["stale_bindings"]


def test_asset_sync_maps_person_to_character_and_preserves_distinct_scene_looks():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    first = plan.scenes[0].beats[0].shots[0]
    first.cast_bindings = [DirectorPlanCastBinding(
        person_id="shen-xia", scene_look_id="outdoor-coat",
        continuity_state={"coat": "white down jacket"}, binding_status="confirmed")]
    second_scene = plan.scenes[0].model_copy(deep=True)
    second_scene.scene_id = "cinema-interior"
    second_scene.order = 1
    second_scene.scene_ref = "电影院内景"
    second_scene.beats[0].beat_id = "beat-interior"
    second_scene.beats[0].shots[0].shot_id = "shot-interior"
    second_scene.beats[0].shots[0].cast_bindings = [DirectorPlanCastBinding(
        person_id="shen-xia", scene_look_id="indoor-knitwear",
        continuity_state={"coat": "removed"}, binding_status="confirmed")]
    plan.scenes.append(second_scene)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    context = pipeline.project_episode_visual_context("film")
    assert {item.scene_look_id for item in context.characters} == {"outdoor-coat", "indoor-knitwear"}
    assert all(item.character_asset_ids == ["shen-xia-young"] for item in context.characters)
    result = pipeline.sync_episode_assets_from_shooting_plan("film")
    character_bindings = [item for item in result["bindings"] if item["asset_type"] == "character"]
    assert len(character_bindings) == 1
    assert character_bindings[0]["asset_id"] == "shen-xia-young"
    assert character_bindings[0]["scene_ids"] == ["scene-cinema", "cinema-interior"]
    assert pipeline._episode_asset_context_prompt(script, "character", "shen-xia-young") == ""


def test_shot_context_separates_person_ids_from_character_asset_ids():
    pipeline, _ = make_pipeline()
    plan = make_plan(pipeline)
    shot = plan.scenes[0].beats[0].shots[0]
    shot.cast_bindings = [DirectorPlanCastBinding(person_id="shen-xia")]
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    context = pipeline.project_episode_visual_context("film")

    assert context.shots[0].character_ids == ["shen-xia-young"]
    assert context.shots[0].person_ids == ["shen-xia"]


def test_multi_era_person_requires_explicit_variant_before_asset_binding():
    pipeline, script = make_pipeline()
    career = Character(id="shen-xia-career", name="沈夏（职场）", description="职场时期", base_character_id="shen-xia")
    script.characters.append(career)
    script.art_direction.director_profile.story_map.people[0].variant_character_ids.append(career.id)
    pipeline.resolve_episode_assets.return_value["characters"].append(career)
    plan = make_plan(pipeline)
    plan.scenes[0].beats[0].shots[0].character_ids = []
    plan.scenes[0].beats[0].shots[0].cast_bindings = [DirectorPlanCastBinding(person_id="shen-xia")]
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    result = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert any(item.get("reason") == "era_variant_unresolved" for item in result["unresolved_bindings"])
    assert not any(item["asset_type"] == "character" for item in result["bindings"])
    assert result["context"]["shots"][0]["character_ids"] == []
    assert result["context"]["shots"][0]["person_ids"] == ["shen-xia"]


def test_shot_look_overrides_episode_character_default_without_adding_both_looks():
    pipeline, script = make_pipeline()
    career = Character(id="shen-xia-career", name="沈夏（职场）", description="职场时期", base_character_id="shen-xia")
    script.characters.append(career)
    script.art_direction.director_profile.story_map.people[0].variant_character_ids.append(career.id)
    pipeline.resolve_episode_assets.return_value["characters"].append(career)
    script.episode_person_asset_bindings["shen-xia"] = "shen-xia-young"
    plan = make_plan(pipeline)
    first = plan.scenes[0].beats[0].shots[0]
    first.cast_bindings = [DirectorPlanCastBinding(person_id="shen-xia", binding_status="confirmed")]
    second = first.model_copy(deep=True)
    second.shot_id = "shot-career"
    second.order = 1
    second.cast_bindings = [DirectorPlanCastBinding(
        person_id="shen-xia", era_variant_id="shen-xia-career", binding_status="confirmed")]
    plan.scenes[0].beats[0].shots.append(second)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)

    context = pipeline.project_episode_visual_context("film")
    assert context.shots[0].character_ids == ["shen-xia-young"]
    assert context.shots[1].character_ids == ["shen-xia-career"]
    assert {item.era_variant_id: item.character_asset_ids for item in context.characters} == {
        None: ["shen-xia-young"], "shen-xia-career": ["shen-xia-career"],
    }


def test_explicit_binding_resolves_legacy_plan_person_after_asset_id_changes():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    shot = plan.scenes[0].beats[0].shots[0]
    shot.character_ids = ["person-old"]
    shot.cast_bindings = []
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    archived_profile = script.art_direction.director_profile.model_copy(deep=True)
    archived_profile.story_map = DirectorStoryMap.model_validate({
        **archived_profile.story_map.model_dump(),
        "people": [{"person_id": "person-old", "display_name": "沈夏",
                    "variant_character_ids": ["person-old"]}],
    })
    script.director_profile_revisions.append(DirectorProfileRevision(
        revision=1, content_hash="historical", profile=archived_profile, confirmed_at=1))
    script.art_direction.director_profile.story_map = None
    script.characters[0].id = "replacement-asset"
    pipeline.resolve_episode_assets.side_effect = lambda episode, **_: {
        "characters": episode.characters, "scenes": episode.scenes, "props": episode.props}

    before = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert "person-old" not in script.episode_person_asset_bindings
    assert before["context"]["characters"][0]["character_asset_ids"] == []
    assert before["context"]["characters"][0]["person_label"] == "沈夏"
    repeated = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert repeated["context"]["shots"] == before["context"]["shots"]
    assert len(script.characters) == 1
    confirmed_plan = script.director_shooting_plan_revisions[-1].model_dump()
    with pytest.raises(ValueError, match="revision changed"):
        pipeline.bind_episode_person_asset("film", "person-old", "replacement-asset", 0)
    with pytest.raises(ValueError, match="not available"):
        pipeline.bind_episode_person_asset("film", "person-old", "missing", 1)

    bound = pipeline.bind_episode_person_asset("film", "person-old", "replacement-asset", 1)
    assert bound["context"]["shots"][0]["character_ids"] == ["replacement-asset"]
    assert bound["context"]["characters"][0]["character_asset_ids"] == ["replacement-asset"]
    assert any(item["asset_type"] == "character" and item["asset_id"] == "replacement-asset"
               for item in bound["bindings"])
    assert Script.model_validate(script.model_dump()).episode_person_asset_bindings == {
        "person-old": "replacement-asset"}
    assert script.director_shooting_plan_revisions[-1].model_dump() == confirmed_plan

    script.characters = [item for item in script.characters if item.id != "replacement-asset"]
    missing = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert "person-old" not in script.episode_person_asset_bindings
    assert missing["context"]["characters"][0]["character_asset_ids"] == []
    assert script.characters == []
    assert script.director_shooting_plan_revisions[-1].model_dump() == confirmed_plan


def test_sync_reuses_existing_candidate_after_explicit_asset_is_deleted():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    shot = plan.scenes[0].beats[0].shots[0]
    shot.character_ids = ["shen-xia"]
    shot.cast_bindings = [DirectorPlanCastBinding(person_id="shen-xia")]
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    script.episode_person_asset_bindings["shen-xia"] = "deleted-asset"

    result = pipeline.sync_episode_assets_from_shooting_plan("film")

    assert script.episode_person_asset_bindings.get("shen-xia") is None
    assert len(script.characters) == 1
    assert result["context"]["shots"][0]["character_ids"] == ["shen-xia-young"]
    assert result["context"]["characters"][0]["character_asset_ids"] == ["shen-xia-young"]


def test_sync_does_not_recreate_missing_scene_and_prop_ids():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    scene = plan.scenes[0]
    scene.scene_asset_id = "old-scene"
    scene.prop_ids = ["old-prop"]
    shot = scene.beats[0].shots[0]
    shot.scene_binding = DirectorPlanSceneBinding(scene_asset_id="old-shot-scene")
    shot.prop_ids = ["old-prop"]
    shot.prop_bindings = [DirectorPlanPropBinding(prop_id="old-prop")]
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    confirmed = script.director_shooting_plan_revisions[-1].model_dump()
    pipeline.resolve_episode_assets.side_effect = lambda episode, **_: {
        "characters": episode.characters, "scenes": episode.scenes, "props": episode.props}

    first = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert script.episode_scene_asset_replacements == {}
    assert script.episode_prop_asset_replacements == {}
    assert {item.id for item in script.scenes} == {"cinema"}
    assert {item.id for item in script.props} == {"ticket"}
    assert first["context"]["scenes"][0]["scene_asset_id"] == "old-scene"
    assert first["context"]["shots"][0]["scene_asset_id"] == "old-shot-scene"
    assert first["context"]["shots"][0]["prop_ids"] == ["old-prop"]
    assert script.director_shooting_plan_revisions[-1].model_dump() == confirmed

    pipeline.sync_episode_assets_from_shooting_plan("film")
    assert len(script.scenes) == 1
    assert len(script.props) == 1

    bound_scene = pipeline.bind_episode_plan_asset("film", "scene", "old-scene", "cinema", 1)
    bound_prop = pipeline.bind_episode_plan_asset("film", "prop", "old-prop", "ticket", 1)
    assert bound_scene["context"]["scenes"][0]["scene_asset_id"] == "cinema"
    assert bound_prop["context"]["shots"][0]["prop_ids"] == ["ticket"]
    with pytest.raises(ValueError, match="revision changed"):
        pipeline.bind_episode_plan_asset("film", "prop", "old-prop", "ticket", 0)
    assert script.director_shooting_plan_revisions[-1].model_dump() == confirmed


def test_confirmed_plan_preserves_identity_but_explicit_deletion_does_not_restore_assets():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].scene_asset_id = "cinema"
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    revision = script.director_shooting_plan_revisions[-1]
    identities = {(item.asset_type, item.asset_id): item for item in revision.asset_identities}
    assert identities[("character", "shen-xia-young")].description == "温婉的大学生"
    assert identities[("scene", "cinema")].name == "电影院入口"
    assert identities[("prop", "ticket")].description == "一张电影票"
    confirmed = revision.model_dump()
    restored_revision = Script.model_validate(script.model_dump()).director_shooting_plan_revisions[-1]
    assert restored_revision.asset_identities == revision.asset_identities

    pipeline.delete_character("film", "shen-xia-young")
    pipeline.delete_scene("film", "cinema")
    pipeline.retire_episode_plan_asset(script, "prop", "ticket")
    script.props = []
    pipeline.resolve_episode_assets.side_effect = lambda episode, **_: {
        "characters": episode.characters, "scenes": episode.scenes, "props": episode.props,
    }
    pipeline.sync_episode_assets_from_shooting_plan("film")
    assert (script.characters, script.scenes, script.props) == ([], [], [])
    assert script.retired_plan_asset_ids == {
        "character": ["shen-xia-young"], "scene": ["cinema"], "prop": ["ticket"],
    }
    assert revision.model_dump() == confirmed
    pipeline.sync_episode_assets_from_shooting_plan("film")
    assert (script.characters, script.scenes, script.props) == ([], [], [])


def test_plan_asset_group_rebinding_changes_all_sources_atomically():
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].scene_asset_id = "old-scene-a"
    plan.scenes[0].beats[0].shots[0].scene_binding = DirectorPlanSceneBinding(
        scene_asset_id="old-scene-b")
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    pipeline.resolve_episode_assets.side_effect = lambda episode, **_: {
        "characters": episode.characters, "scenes": episode.scenes, "props": episode.props}
    pipeline.sync_episode_assets_from_shooting_plan("film")
    source_ids = ["old-scene-a", "old-scene-b"]

    with pytest.raises(ValueError, match="not in the confirmed shooting plan"):
        pipeline.bind_episode_plan_asset("film", "scene", source_ids + ["unknown"], "cinema", 1)
    assert source_ids[0] not in script.episode_scene_asset_replacements

    grouped = pipeline.bind_episode_plan_asset("film", "scene", source_ids, "cinema", 1)
    assert {script.episode_scene_asset_replacements[item] for item in source_ids} == {"cinema"}
    assert grouped["context"]["scenes"][0]["scene_asset_id"] == "cinema"
    assert grouped["context"]["shots"][0]["scene_asset_id"] == "cinema"
    assert len([item for item in grouped["bindings"] if item["asset_type"] == "scene"
                and item["status"] != "stale"]) == 1


def test_sync_only_marks_assets_affected_by_a_plan_change():
    from src.apps.comic_gen.models import Scene

    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    plan.scenes[0].scene_asset_id = "cinema"
    restaurant = Scene(id="restaurant", name="餐馆", description="餐馆")
    script.scenes.append(restaurant)
    pipeline.resolve_episode_assets.return_value["scenes"].append(restaurant)
    second_scene = plan.scenes[0].model_copy(deep=True)
    second_scene.scene_id = "scene-restaurant"
    second_scene.scene_asset_id = "restaurant"
    second_scene.order = 1
    second_scene.beats[0].beat_id = "beat-restaurant"
    second_scene.beats[0].shots[0].shot_id = "shot-restaurant"
    plan.scenes.append(second_scene)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    pipeline.sync_episode_assets_from_shooting_plan("film")

    plan.scenes[1].time_anchor = "冬季夜间"
    pipeline.save_director_shooting_plan_draft("film", 1, 1, plan)
    pipeline.apply_director_shooting_plan("film", plan, 1, 2)
    result = pipeline.sync_episode_assets_from_shooting_plan("film")
    assert any(item["asset_id"] == "cinema" for item in result["reusable_bindings"])
    assert any(item["asset_id"] == "restaurant" for item in result["changed_bindings"])

def test_style_save_preserves_episode_assets_and_director_profile():
    pipeline, script = make_pipeline()
    asset_ids_before = (
        [item.id for item in script.characters],
        [item.id for item in script.scenes],
        [item.id for item in script.props],
    )
    profile_before = script.art_direction.director_profile

    updated = pipeline.save_art_direction(
        "film",
        "japanese-live-action",
        {"name": "日系写实", "positive_prompt": "自然光、克制色彩"},
    )

    assert (
        [item.id for item in updated.characters],
        [item.id for item in updated.scenes],
        [item.id for item in updated.props],
    ) == asset_ids_before
    assert updated.art_direction.director_profile == profile_before


def test_adopting_new_director_interpretation_creates_new_plan_revision():
    pipeline, script = make_pipeline()
    old_plan = make_plan(pipeline)
    pipeline.save_director_shooting_plan_draft("film", 1, 0, old_plan)
    pipeline.apply_director_shooting_plan("film", old_plan, 0, 1)

    script.art_direction.director_profile.revision = 4
    script.art_direction.director_profile.content_hash = "director-hash-v4"
    lineage = pipeline.director_shooting_plan_lineage("film")
    aligned_plan = old_plan.model_copy(update={
        "director_profile_revision": lineage["director_profile_revision"],
        "director_profile_hash": lineage["director_profile_hash"],
        "effective_style_hash": lineage["effective_style_hash"],
    })
    pipeline.save_director_shooting_plan_draft("film", 1, 1, aligned_plan)
    pipeline.apply_director_shooting_plan("film", aligned_plan, 1, 2)

    assert [item.revision for item in script.director_shooting_plan_revisions] == [1, 2]
    assert script.director_shooting_plan_revisions[0].plan.director_profile_revision == 3
    assert script.director_shooting_plan_revisions[1].plan.director_profile_revision == 4


def test_confirmation_allows_missing_performance_physics_or_lighting_for_later_editing():
    pipeline, _ = make_pipeline()
    plan = make_plan(pipeline).model_dump()
    shot = plan["scenes"][0]["beats"][0]["shots"][0]
    shot["action_physics"] = ""
    shot["lighting"]["key_source"] = ""

    pipeline.save_director_shooting_plan_draft("film", 1, 0, plan)
    confirmed = pipeline.apply_director_shooting_plan("film", plan, 0, 1)
    assert confirmed.director_shooting_plan_revisions[-1].revision == 1


def test_long_plan_batch_cache_shape_resumes_completed_chunks(monkeypatch):
    pipeline, _ = make_pipeline()
    chunk_refs = ["source:chars-0-25", "source:chars-25-50"]
    chunks = [
        {"source_ref": chunk_refs[0], "char_start": 0, "char_end": 25, "text": "scene start"},
        {"source_ref": chunk_refs[1], "char_start": 25, "char_end": 50, "text": "scene continuation"},
    ]
    monkeypatch.setattr("src.apps.comic_gen.llm.split_director_source", lambda *args, **kwargs: chunks)
    first_result = valid_chunk()
    continued_scene = raw_scene(continues_previous_scene=True)
    second_result = valid_chunk(continued_scene)
    pipeline.script_processor.plan_director_shooting_chunk.side_effect = [first_result, RuntimeError("temporary provider error")]
    saved_batches = []

    with pytest.raises(RuntimeError, match="temporary provider error"):
        pipeline.preview_director_shooting_plan(
            "film",
            save_batch=lambda index, source_ref, result: saved_batches.append((index, source_ref, result)) or True,
        )
    assert saved_batches[0][2]["result"] == first_result

    pipeline.script_processor.plan_director_shooting_chunk.side_effect = [second_result]
    plan = pipeline.preview_director_shooting_plan(
        "film",
        load_batches=lambda: {
            0: {"source_ref": chunk_refs[0], "frames": saved_batches[0][2]},
        },
    )

    assert pipeline.script_processor.plan_director_shooting_chunk.call_count == 3
    assert len(plan.scenes) == 1
    assert plan.scenes[0].source_chunk_refs == chunk_refs
    assert len(plan.scenes[0].beats) == 2


def test_plan_contract_failure_identifies_source_chunk(monkeypatch):
    pipeline, _ = make_pipeline()
    chunks = [
        {"source_ref": "source:first", "text": "scene start"},
        {"source_ref": "source:second", "text": "scene continuation"},
    ]
    monkeypatch.setattr("src.apps.comic_gen.llm.split_director_source", lambda *args, **kwargs: chunks)
    pipeline.script_processor.plan_director_shooting_chunk.side_effect = [
        valid_chunk(), DirectorShootingChunkError("contract_violation", "必须返回至少一个 scene"),
    ]

    with pytest.raises(DirectorShootingChunkError) as failure:
        pipeline.preview_director_shooting_plan("film")

    assert "第 2/2 段" in failure.value.public_reason
    assert "必须返回至少一个 scene" in failure.value.public_reason


def test_continued_scene_retains_first_continuity_ids_and_flags_chunk_conflict(monkeypatch):
    pipeline, _ = make_pipeline()
    chunks = [
        {"source_ref": "source:first", "text": "scene start"},
        {"source_ref": "source:second", "text": "scene continuation"},
    ]
    monkeypatch.setattr("src.apps.comic_gen.llm.split_director_source", lambda *args, **kwargs: chunks)
    pipeline.script_processor.plan_director_shooting_chunk.side_effect = [
        valid_chunk(raw_scene(place_continuity_id="place-street", time_continuity_id="time-dusk")),
        valid_chunk(raw_scene(continues_previous_scene=True,
                              place_continuity_id="place-shop", time_continuity_id="time-dusk")),
    ]

    plan = pipeline.preview_director_shooting_plan("film")

    assert len(plan.scenes) == 1
    assert plan.scenes[0].place_continuity_id == "place-street"
    assert plan.scenes[0].time_continuity_id == "time-dusk"
    assert any("place_continuity_id" in item for item in plan.unresolved_questions)
    previous_scene = pipeline.script_processor.plan_director_shooting_chunk.call_args_list[1].args[4]
    assert previous_scene["place_continuity_id"] == "place-street"
    assert previous_scene["time_continuity_id"] == "time-dusk"


def test_job_batch_reload_preserves_result_wrapper_consistently(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from src.apps.comic_gen.extraction_jobs import ExtractionJobs

    with ThreadPoolExecutor(max_workers=1) as executor:
        jobs = ExtractionJobs(tmp_path / "director-plan-jobs.db", executor=executor)

        def work(job_id):
            assert jobs.save_batch("owner", "film", "director_shooting_plan:test", job_id, 0,
                                   "source:chars-0-25", {"result": valid_chunk()})
            return {"plan": "done"}

        job = jobs.start("owner", "film", "director_shooting_plan:test", work,
                         pass_job_id=True, total_batches=1)
        deadline = __import__("time").monotonic() + 3
        while __import__("time").monotonic() < deadline:
            result = jobs.get("owner", "film", job["id"])
            if result["status"] != "running":
                break
            __import__("time").sleep(0.01)
        else:
            pytest.fail("director shooting-plan job did not finish")
        loaded = jobs.load_batches("owner", "film", "director_shooting_plan:test")

    assert result["status"] == "completed"
    assert loaded[0]["source_ref"] == "source:chars-0-25"
    assert loaded[0]["frames"]["result"]["scenes"][0]["scene_ref"] == "场景 6 电影院 日 内"


def test_plan_api_keeps_large_resource_separate_and_confirms_without_touching_frames(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    import time
    from fastapi.testclient import TestClient
    from src.apps.comic_gen import api
    from src.apps.comic_gen.extraction_jobs import ExtractionJobs
    from src.apps.identity import UserContext
    from src.apps.studio_access import require_studio_user

    pipeline, script = make_pipeline()
    script.owner_profile_id = "owner"
    plan = make_plan(pipeline)
    user = UserContext("user", "owner", "Test", "")
    frames_before = [frame.model_dump() for frame in script.frames]
    executor = ThreadPoolExecutor(max_workers=1)
    jobs = ExtractionJobs(tmp_path / "plan-api-jobs.db", executor=executor)
    monkeypatch.setattr(api, "pipeline", pipeline)
    monkeypatch.setattr(api, "extraction_jobs", jobs)
    monkeypatch.setattr(api, "_resolve_request_context", lambda *args: (user, False))
    api.app.dependency_overrides[require_studio_user] = lambda: user

    try:
        with TestClient(api.app) as client:
            state = client.get("/projects/film/director-shooting-plan")
            assert state.status_code == 200
            assert state.json()["draft"] is None
            assert state.json()["current_story_events"] == [{
                "id": "event-cinema", "label": "大学阶段 · 走向电影院",
            }]
            assert state.json()["source_chunks"][0]["source_ref"] == plan.scenes[0].source_chunk_refs[0]

            legacy_draft = make_plan(pipeline)
            legacy_scene = legacy_draft.scenes[0]
            legacy_scene.place_continuity_id = "place-cinema"
            legacy_scene.time_continuity_id = "time-day"
            legacy_shot = legacy_scene.beats[0].shots[0]
            legacy_shot.lighting = DirectorPlanLighting(
                key_source="Model paraphrase", color_tone="Warm paraphrase",
                contrast="Soft paraphrase",
            )
            legacy_shot.lighting_override_reason = "Model generated this reason"
            legacy_draft.lighting_baselines = [DirectorPlanLightingBaseline(
                place_continuity_id="place-cinema", time_continuity_id="time-day",
                lighting=DirectorPlanLighting(key_source="Window west", color_tone="Warm"),
            )]
            script.director_shooting_plan_draft = legacy_draft
            projected = client.get("/projects/film/director-shooting-plan").json()["draft"]
            projected_shot = projected["scenes"][0]["beats"][0]["shots"][0]
            assert projected_shot["lighting"]["key_source"] == ""
            assert projected_shot["lighting_override_reason"] == ""
            assert projected_shot["lighting_override_selected"] is False
            assert script.director_shooting_plan_draft.scenes[0].beats[0].shots[0].lighting.key_source == "Model paraphrase"
            script.director_shooting_plan_draft = None

            draft = client.put(
                "/projects/film/director-shooting-plan/draft",
                json={"source_revision": 1, "expected_draft_revision": 0, "plan": plan.model_dump()},
            )
            assert draft.status_code == 200
            assert draft.json()["draft_revision"] == 1

            confirmed = client.post(
                "/projects/film/director-shooting-plan/confirm",
                json={
                    "expected_current_revision": 0,
                    "expected_draft_revision": 1,
                    "plan": plan.model_dump(),
                },
            )
            assert confirmed.status_code == 200
            assert confirmed.json()["current_revision"] == 1
            revision = client.get("/projects/film/director-shooting-plan/revisions/1")
            assert revision.status_code == 200
            assert revision.json()["shot_count"] == 1

            pipeline.script_processor.llm = SimpleNamespace(
                provider="test", _get_default_model=lambda: "test-model",
            )
            saved_config = client.put("/projects/film/prompt_config", json={
                "polish_model": "deepseek-v4.1-flash-peak",
            })
            assert saved_config.status_code == 200
            assert saved_config.json()["prompt_config"]["polish_model"] == "deepseek-v4.1-flash-peak"
            legacy_save = client.put("/projects/film/prompt_config", json={"storyboard_polish": "keep model"})
            assert legacy_save.status_code == 200
            assert legacy_save.json()["prompt_config"]["polish_model"] == "deepseek-v4.1-flash-peak"
            monkeypatch.setattr(api, "studio_uniart_config", lambda: {"api_key": "test", "base_url": "http://gateway.test/v1"})
            monkeypatch.setattr(api, "fetch_uniart_catalog", lambda _config: [{
                "api_model_id": "deepseek-v4.1-flash-peak", "capabilities": ["chat"],
            }])
            def preview_plan(project_id, **kwargs):
                assert project_id == "film"
                assert kwargs["model"] == "llm-nf-all"  # Account screenplay choice supersedes the polish-only override.
                assert kwargs["load_batches"]() == {}
                assert kwargs["save_batch"](
                    0,
                    plan.scenes[0].source_chunk_refs[0],
                    {"result": valid_chunk()},
                )
                return plan
            pipeline.preview_director_shooting_plan = Mock(side_effect=preview_plan)
            job = client.post("/projects/film/director-shooting-plan-jobs", json={})
            assert job.status_code == 202
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                status = client.get(f"/projects/film/director-shooting-plan-jobs/{job.json()['id']}")
                if status.json()["status"] != "running":
                    break
                time.sleep(0.01)
            else:
                pytest.fail("director shooting-plan API job did not finish")
            assert status.json()["result"]["plan"]["scenes"][0]["scene_ref"] == "场景 6 电影院 日 内"
            assert status.json()["progress"] == {"completed": 1, "total": 1}

        ordinary_script = api._script_response_dump(script)
        assert "director_shooting_plan_draft" not in ordinary_script
        assert "director_shooting_plan_revisions" not in ordinary_script
        assert [frame.model_dump() for frame in script.frames] == frames_before
    finally:
        api.app.dependency_overrides.pop(require_studio_user, None)
        executor.shutdown(wait=True)


def test_information_design_rejects_unknown_events_and_hands_off_only_confirmed_plan():
    from src.apps.comic_gen.models import DirectorInformationDesign
    pipeline, script = make_pipeline()
    plan = make_plan(pipeline)
    information = DirectorInformationDesign(
        audience_question='为什么在入口停步？', audience_knows='两人走向入口',
        character_knows='角色看见前方', withhold='未到揭示事件前不展示额外信息',
        presentation='先拍人物反应', source_event_ids=['event-cinema'],
        reveal_event_ids=['invented-event'],
    )
    plan.scenes[0].beats[0].shots[0].information_design = information
    with pytest.raises(ValueError, match='unknown Director story events'):
        pipeline.save_director_shooting_plan_draft('film', 1, 0, plan)
    information.reveal_event_ids = []
    pipeline.save_director_shooting_plan_draft('film', 1, 0, plan)
    assert script.episode_visual_context is None
    pipeline.apply_director_shooting_plan('film', plan, 0, 1)
    context = pipeline.project_episode_visual_context('film')
    assert context.shots[0].information_design == information
    assert context.shooting_plan_revision == 1


def test_generated_information_design_survives_normalization_and_remains_draft():
    from src.apps import director_skills
    pipeline, script = make_pipeline()
    scene = raw_scene()
    scene['beats'][0]['shots'][0]['information_design'] = {
        'audience_question': '入口有什么？', 'withhold': '暂不展示入口内细节',
        'source_event_ids': ['event-cinema'], 'evidence_status': 'needs_review',
    }
    pipeline.script_processor.plan_director_shooting_chunk.return_value = valid_chunk(scene)
    task = next(t for t in director_skills.catalog('shooting_plan') if t['id'] == 'opening-hook')
    snapshot = director_skills.freeze('shooting_plan', [director_skills.SkillSelection(id=task['id'], revision=task['revision'])])
    result = pipeline.preview_director_shooting_plan('film', skill_snapshot=snapshot)
    assert result.scenes[0].beats[0].shots[0].information_design.withhold == '暂不展示入口内细节'
    assert result.creative_skill_run[0]['id'] == 'opening-hook'
    assert script.episode_visual_context is None
    assert pipeline.script_processor.plan_director_shooting_chunk.call_args.args[1]['selected_creative_methods'] == snapshot
