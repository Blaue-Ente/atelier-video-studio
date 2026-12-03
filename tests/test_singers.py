import pytest

from app.errors import ValidationFailed


def _two(store):
    store.save_character({"id": "mira", "name": "Мира", "description": "30s, dark curls",
                          "profile": {"singer": True, "voice": "female"}})
    store.save_character({"id": "ivan", "name": "Иван", "description": "40s, grey coat"})


def test_list_singers_only_flagged(runtime):
    _two(runtime.consistency)
    singers = runtime.consistency.list_singers()
    assert [s.id for s in singers] == ["mira"] and singers[0].profile["voice"] == "female"


def test_get_singer_refuses_plain_character(runtime):
    _two(runtime.consistency)
    assert runtime.consistency.get_singer("mira").name == "Мира"
    with pytest.raises(ValidationFailed):
        runtime.consistency.get_singer("ivan")
    with pytest.raises(ValidationFailed):
        runtime.consistency.get_singer("nobody")


def test_api_singers(client, runtime):
    _two(runtime.consistency)
    response = client.get("/api/singers")
    assert response.status_code == 200
    singers = response.json()["singers"]
    assert singers == [{"id": "mira", "name": "Мира", "voice": "female", "description": "30s, dark curls",
                        "portrait_url": None, "has_refs": False}]
