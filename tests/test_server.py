from nightschool import server


def test_profile_and_lock_locations_can_be_moved(tmp_path, monkeypatch):
    monkeypatch.setenv("NIGHTSCHOOL_PROFILE", str(tmp_path / "p.json"))
    monkeypatch.setenv("NIGHTSCHOOL_GPU_LOCK", str(tmp_path / "gpu.lock"))
    assert server.profile_path() == tmp_path / "p.json"
    with server.GpuLock():
        try:
            with server.GpuLock():
                raise AssertionError("the GPU lock let a second user in")
        except server.GpuBusy:
            pass


def test_absolute_paths_from_the_engine_are_kept_relative_ones_are_under_engine(tmp_path):
    assert server._resolve(str(tmp_path / "m.gguf")) == tmp_path / "m.gguf"
    assert server._resolve("models/m.gguf") == server.ENGINE / "models" / "m.gguf"


def test_missing_profile_says_where_to_get_one(tmp_path, monkeypatch):
    monkeypatch.setenv("NIGHTSCHOOL_PROFILE", str(tmp_path / "none.json"))
    try:
        server.Server()
        raise AssertionError("no error")
    except FileNotFoundError as e:
        assert "nsengine" in str(e)
