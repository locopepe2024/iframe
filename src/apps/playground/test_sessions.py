from pathlib import Path

import pytest

from src.apps.playground.models import GenerateRequest, PlaygroundDraft, PlaygroundGeneration, PlaygroundMode
from src.apps.playground.service import PlaygroundService
from src.apps.playground.storage import PlaygroundStorage


def make_storage(tmp_path: Path) -> PlaygroundStorage:
    return PlaygroundStorage(
        owner_user_id="user-a",
        owner_profile_id="profile-a",
        history_path=str(tmp_path / "history.json"),
        templates_path=str(tmp_path / "templates.json"),
        sessions_path=str(tmp_path / "sessions.json"),
    )


def test_sessions_keep_independent_generation_history(tmp_path: Path):
    storage = make_storage(tmp_path)
    service = PlaygroundService(storage)
    first = storage.create_session("第一版")
    second = storage.create_session("第二版")

    first_run = service.create_generation(GenerateRequest(mode=PlaygroundMode.T2I, model_id="image-a", prompt="red fox", session_id=first.id))
    second_run = service.create_generation(GenerateRequest(mode=PlaygroundMode.T2V, model_id="video-a", prompt="fox running", session_id=second.id))

    assert [item.id for item in storage.list_history(session_id=first.id)] == [first_run.id]
    assert [item.id for item in storage.list_history(session_id=second.id)] == [second_run.id]
    assert storage.get_session(first.id).draft.prompt == "red fox"
    assert storage.get_session(second.id).draft.prompt == "fox running"


@pytest.mark.parametrize('mode', [PlaygroundMode.T2I, PlaygroundMode.T2V])
def test_tavern_tasks_stay_out_of_workbench_after_reload(tmp_path: Path, mode):
    storage = make_storage(tmp_path)
    service = PlaygroundService(storage)
    studio = service.create_generation(GenerateRequest(mode=mode, model_id='studio', prompt='draft'))
    task = service.create_generation(GenerateRequest(mode=mode, model_id='scene', prompt='shot', source='tavern'))
    assert task.session_id is None
    restored = make_storage(tmp_path)
    assert restored.get_generation(task.id).session_id is None
    assert [session.id for session in restored.list_sessions()] == [studio.session_id]
    assert [item.id for item in restored.list_history(source='workbench')] == [studio.id]
    assert {item.id for item in restored.list_history()} == {studio.id, task.id}


def test_generation_records_edit_source(tmp_path: Path):
    storage = make_storage(tmp_path)
    service = PlaygroundService(storage)
    session = storage.create_session()
    root = service.create_generation(GenerateRequest(mode=PlaygroundMode.T2I, model_id="image-a", prompt="first", session_id=session.id))
    child = service.create_generation(GenerateRequest(mode=PlaygroundMode.I2I, model_id="image-a", prompt="refine", input_media=["source.png"], session_id=session.id, parent_generation_id=root.id))

    assert child.parent_generation_id == root.id
    assert storage.get_session(session.id).draft.parent_generation_id == child.id


def test_library_studio_reference_resolves_before_generation_and_keeps_alias(tmp_path: Path, monkeypatch):
    from src.apps.studio_access import studio_media_url, studio_owner_dir
    from src.models.reference_binding import bind_reference_names

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LUMENX_MEDIA_SIGNING_KEY", "test-signing-key")
    image = Path(studio_owner_dir("profile-a")) / "assets" / "suyan.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"image")
    stored = str(image.relative_to("output"))
    signed = studio_media_url("profile-a", stored)
    service = PlaygroundService(make_storage(tmp_path))

    generation = service.create_generation(GenerateRequest(
        mode=PlaygroundMode.I2I,
        model_id="uniart/image-model",
        prompt="@苏砚 持剑站立",
        input_media=[signed],
        media_names={signed.split("?", 1)[0]: "苏砚"},
    ))

    resolved = str(image)
    assert generation.input_media == [resolved]
    assert Path(generation.input_media[0]).read_bytes() == b"image"
    assert generation.media_names == {resolved: "苏砚"}
    assert bind_reference_names(generation.prompt, [generation.media_names[resolved]]) == "@1 持剑站立"

    foreign_image = Path(studio_owner_dir("another-profile")) / "assets" / "foreign.png"
    foreign_image.parent.mkdir(parents=True)
    foreign_image.write_bytes(b"other image")
    foreign_signed = studio_media_url("another-profile", str(foreign_image.relative_to("output")))
    with pytest.raises(ValueError, match="another owner"):
        service.create_generation(GenerateRequest(
            mode=PlaygroundMode.I2I,
            model_id="uniart/image-model",
            prompt="@foreign.png",
            input_media=[foreign_signed],
            media_names={foreign_signed: "foreign.png"},
        ))


def test_legacy_history_moves_into_history_session(tmp_path: Path):
    history_path = tmp_path / "history.json"
    legacy = PlaygroundGeneration(
        id="legacy-run",
        mode=PlaygroundMode.T2I,
        model_id="image-a",
        prompt="legacy prompt",
        created_at="2026-09-01T00:00:00+00:00",
    )
    history_path.write_text(f"[{legacy.model_dump_json()}]", encoding="utf-8")

    storage = make_storage(tmp_path)

    assert len(storage.list_sessions()) == 1
    session = storage.list_sessions()[0]
    assert session.title == "历史创作"
    assert storage.list_history(session_id=session.id)[0].id == "legacy-run"
    assert session.draft == PlaygroundDraft(mode=PlaygroundMode.T2I, model_id="image-a", prompt="legacy prompt", parent_generation_id="legacy-run")
    assert session.owner_profile_id == "profile-a"
    assert storage.list_history(session_id=session.id)[0].owner_profile_id == "profile-a"


def test_first_last_frame_requires_exactly_two_images():
    with pytest.raises(ValueError, match="exactly two images"):
        GenerateRequest(
            mode=PlaygroundMode.F2V,
            model_id="uniart/minimax-h3-vip",
            prompt="@1 到 @2 transition",
            input_media=["first.png"],
        )

    request = GenerateRequest(
        mode=PlaygroundMode.F2V,
        model_id="uniart/minimax-h3-vip",
        prompt="@1 到 @2 transition",
        input_media=["first.png", "last.png"],
    )
    assert request.input_media == ["first.png", "last.png"]


def test_delete_session_removes_only_its_history_and_persists(tmp_path):
    storage = make_storage(tmp_path)
    service = PlaygroundService(storage)
    first = storage.create_session('first')
    second = storage.create_session('second')
    run = service.create_generation(GenerateRequest(mode=PlaygroundMode.T2I, model_id='test', prompt='test', session_id=first.id))
    with pytest.raises(ValueError, match='active'):
        storage.delete_session(first.id)
    assert storage.get_session(first.id)
    run.status = 'completed'
    storage.update_generation(run)
    assert storage.delete_session(first.id)
    restored = make_storage(tmp_path)
    assert restored.get_session(first.id) is None
    assert restored.get_generation(run.id) is None
    assert restored.get_session(second.id)
    assert not restored.delete_session('missing')


def test_h3_video_submission_uses_canonical_prompt_without_model_name_error(tmp_path, monkeypatch):
    storage = make_storage(tmp_path)
    service = PlaygroundService(storage)
    service._load_provider_config = lambda: {"base_url": "https://uniart.test", "api_key": "test"}
    captured = {}

    class FakeUniArtVideoModel:
        def __init__(self, _config):
            pass

        def generate(self, prompt, output_path, **kwargs):
            captured["prompt"] = prompt
            kwargs["on_task_submitted"]("upstream-task")
            return output_path, 0.0

    monkeypatch.setattr("src.models.uniart.UniArtVideoModel", FakeUniArtVideoModel)
    monkeypatch.setattr("src.models.mulerouter.MuleRouterVideoModel", FakeUniArtVideoModel)

    generation = PlaygroundGeneration(
        id="h3-generation",
        owner_user_id="user-a",
        owner_profile_id="profile-a",
        mode=PlaygroundMode.R2V,
        model_id="uniart/minimax-h3-vip",
        prompt="@identity.jpg is the subject; @motion.mp4 supplies motion.",
        input_media=["https://cdn.example/identity.jpg", "https://cdn.example/motion.mp4"],
        media_names={"https://cdn.example/identity.jpg": "identity.jpg", "https://cdn.example/motion.mp4": "motion.mp4"},
        parameters={"resolution": "720p", "duration": 15},
        created_at="2026-10-03T00:00:00+00:00",
    )

    service._generate_video_mulerouter(generation, str(tmp_path / "result.mp4"))

    assert captured["prompt"] == "<Picture 1> is the subject; <Video 1> supplies motion."
    assert generation.provider_tasks == {"0": "upstream-task"}


def test_t2v_with_attachments_requires_explicit_reference_mode(tmp_path):
    storage = make_storage(tmp_path)
    service = PlaygroundService(storage)
    generation = PlaygroundGeneration(
        id="h3-agent-t2v",
        owner_user_id="user-a",
        owner_profile_id="profile-a",
        mode=PlaygroundMode.T2V,
        model_id="uniart/minimax-h3-vip",
        prompt="<Picture 1> is the first frame; make her dance.",
        input_media=["https://cdn.example/identity.jpg"],
        media_names={"https://cdn.example/identity.jpg": "Screenshot.png"},
        parameters={"resolution": "720p", "duration": 15},
        created_at="2026-10-04T00:00:00+00:00",
    )

    with pytest.raises(ValueError, match="请切换到图生视频或全能视频"):
        service._generate_video_mulerouter(generation, str(tmp_path / "result.mp4"))


def test_h3_v2_i2v_keeps_single_frame_transport(tmp_path, monkeypatch):
    storage = make_storage(tmp_path)
    service = PlaygroundService(storage)
    service._load_provider_config = lambda: {"base_url": "https://uniart.test", "api_key": "test"}
    captured = {}

    class FakeUniArtVideoModel:
        def __init__(self, _config):
            pass

        def generate(self, prompt, output_path, **kwargs):
            captured.update(prompt=prompt, kwargs=kwargs)
            return output_path, 0.0

    monkeypatch.setattr("src.models.uniart.UniArtVideoModel", FakeUniArtVideoModel)
    monkeypatch.setattr("src.models.mulerouter.MuleRouterVideoModel", FakeUniArtVideoModel)
    generation = PlaygroundGeneration(
        id="h3-i2v",
        owner_user_id="user-a",
        owner_profile_id="profile-a",
        mode=PlaygroundMode.I2V,
        model_id="uniart/minimax-h3-vip",
        prompt="<Picture 1> is the subject; make her dance.",
        input_media=["https://cdn.example/identity.jpg"],
        media_names={"https://cdn.example/identity.jpg": "Screenshot.png"},
        parameters={"resolution": "720p", "duration": 15},
        created_at="2026-10-04T00:00:00+00:00",
    )

    service._generate_video_mulerouter(generation, str(tmp_path / "result.mp4"))

    assert generation.mode is PlaygroundMode.I2V
    assert captured["kwargs"]["mode"] == "image2video"
    assert "ref_image_urls" not in captured["kwargs"]
    assert captured["kwargs"]["img_url"] == "https://cdn.example/identity.jpg"


@pytest.mark.parametrize("mode", ["t2v", "i2v", "r2v"])
def test_video_resolution_to_provider(tmp_path, monkeypatch, mode):
    from fastapi import BackgroundTasks, HTTPException
    from unittest.mock import Mock
    from src.apps.playground import api
    from src.models.uniart import UniArtVideoModel

    storage = make_storage(tmp_path)
    service = PlaygroundService(storage)
    monkeypatch.setattr(api, "_service_for", lambda identity: service)
    monkeypatch.setattr(api, "_public_generation", lambda generation, identity: generation)
    monkeypatch.setattr(service, "_load_provider_config", lambda: {})
    submit = Mock()
    monkeypatch.setattr(UniArtVideoModel, "generate", submit)
    media = [] if mode == "t2v" else ["https://example.test/image.png"]
    if mode == "r2v":
        media.extend(["https://example.test/clip.mp4", "https://example.test/voice.wav"])
    names = {path: f"ref{index}" for index, path in enumerate(media, 1)}
    prompt = "test " + " ".join(f"@{name}" for name in names.values())
    payload = dict(mode=mode, model_id="uniart/seedance-2.5-vip", prompt=prompt, input_media=media, media_names=names)
    for missing in (None, "", "  "):
        tasks = BackgroundTasks()
        with pytest.raises(HTTPException) as caught:
            api.generate(GenerateRequest(**payload, parameters={"resolution": missing}), tasks, None)
        assert caught.value.status_code == 422
        assert not tasks.tasks
    parameters = {"resolution": "1080p", "duration": 5, "aspect_ratio": "16:9"}
    tasks = BackgroundTasks()
    generation = api.generate(GenerateRequest(**payload, parameters=parameters), tasks, None)
    assert len(tasks.tasks) == 1
    saved = make_storage(tmp_path).get_generation(generation.id)
    assert saved.parameters == parameters
    assert saved.input_media == media
    service._generate_video_mulerouter(saved, str(tmp_path / "result.mp4"))
    assert submit.call_count == 1
    for key, value in parameters.items():
        assert submit.call_args.kwargs[key] == value
    if mode == "r2v":
        assert submit.call_args.kwargs["ref_video_urls"] == media[1:2]
        assert submit.call_args.kwargs["ref_audio_urls"] == media[2:]
