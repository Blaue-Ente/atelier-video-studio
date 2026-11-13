from __future__ import annotations

import base64

from tests.conftest import TINY_PNG

TINY_DATA = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode("ascii")


def test_gallery_upload_tag_delete_and_use_as_frame(client, runtime, fake_provider):
    uploaded = client.post(
        "/api/assets/upload",
        json={"data_url": TINY_DATA, "title": "hero still", "tags": ["upload", "hero"]},
    )
    assert uploaded.status_code == 200
    asset = uploaded.json()["asset"]
    assert asset["kind"] == "image"
    assert asset["title"] == "hero still"
    file_res = client.get(f"/api/assets/{asset['id']}/file")
    assert file_res.status_code == 200
    assert file_res.content.startswith(b"\x89PNG")

    patched = client.patch(
        f"/api/assets/{asset['id']}",
        json={"title": "hero v2", "tags": ["hero", "frame"]},
    )
    assert patched.json()["asset"]["title"] == "hero v2"

    filtered = client.get("/api/assets?tag=hero")
    assert any(item["id"] == asset["id"] for item in filtered.json()["assets"])

    created = client.post(
        "/api/jobs",
        json={
            "provider": "fake",
            "model": "fake/demo",
            "prompt": "walks into the trees",
            "duration": 4,
            "resolution": "720p",
            "first_frame_asset_id": asset["id"],
        },
    )
    assert created.status_code == 200
    assert fake_provider.submitted[-1].first_frame.startswith("data:image")

    deleted = client.delete(f"/api/assets/{asset['id']}")
    assert deleted.status_code == 200
    missing = client.get(f"/api/assets/{asset['id']}")
    assert missing.status_code == 404


def test_character_roundtrip(client):
    saved = client.post(
        "/api/characters",
        json={"name": "Hero", "description": "tall, scar, grey coat", "seed": 11, "images": [TINY_DATA]},
    )
    assert saved.status_code == 200
    entity = saved.json()["character"]
    assert entity["name"] == "Hero"
    assert entity["image_count"] == 1
    listed = client.get("/api/characters")
    assert listed.json()["characters"][0]["id"] == entity["id"]
    photo = client.get(entity["image_urls"][0])
    assert photo.status_code == 200
    gone = client.delete(f"/api/characters/{entity['id']}")
    assert gone.status_code == 200
