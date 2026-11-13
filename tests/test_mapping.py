from app.providers.mapping import get_path, interpolate, map_status, omit_empty


def test_get_path_nested_and_index():
    data = {"task": {"status": "TASK_STATUS_SUCCEED"}, "videos": [{"video_url": "https://x/v.mp4"}]}
    assert get_path(data, "task.status") == "TASK_STATUS_SUCCEED"
    assert get_path(data, "videos.0.video_url") == "https://x/v.mp4"
    assert get_path(data, "videos.1.video_url") is None


def test_interpolate_dollar_and_mustache():
    ctx = {"job_id": "abc", "prompt": "hi"}
    assert interpolate("$job_id", ctx) == "abc"
    assert interpolate("/v3/async/task-result?x={{job_id}}", ctx) == "/v3/async/task-result?x=abc"
    assert interpolate({"prompt": "$prompt", "n": None}, ctx)["prompt"] == "hi"


def test_omit_empty_keeps_false():
    cleaned = omit_empty({"a": None, "b": "", "c": False, "d": 0, "e": "ok"})
    assert "a" not in cleaned
    assert "b" not in cleaned
    assert cleaned["c"] is False
    assert cleaned["d"] == 0
    assert cleaned["e"] == "ok"


def test_status_map():
    mapping = {"TASK_STATUS_SUCCEED": "completed", "queued": "pending"}
    assert map_status("TASK_STATUS_SUCCEED", mapping) == "completed"
    assert map_status("other", mapping) == "other"
