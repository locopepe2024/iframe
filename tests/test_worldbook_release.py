import json

import pytest

from src.apps import platform_reference_catalog as catalog


def test_incremental_release(tmp_path, monkeypatch):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"schema_version": 1, "resources": []}))
    monkeypatch.setattr(catalog, "publisher_is_authorized", lambda owner: owner == "author")

    def submit(episode, secret, owner="author"):
        return catalog.submit_worldbook_candidate(
            creator_profile_id=owner, series_id="fog", episode_id=episode, title="雾港夜航",
            snapshot={"episodeId": episode, "facts": [secret]}, rights_confirmed=True, path=path,
        )

    def approve(item):
        catalog.promote_resource(item["platform_resource_id"], "reviewer", item["provenance"]["content_sha256"], path)

    with pytest.raises(PermissionError):
        submit("one", "秘密", "player")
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
