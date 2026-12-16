import os
import shutil
import time

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("mkvmerge"), reason="MKVToolNix not installed")


@pytest.fixture()
def client(tmp_path, test_set, monkeypatch):
    monkeypatch.setenv("FUSION_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("FUSION_MEDIA_ROOTS", os.pathsep.join([str(test_set), str(tmp_path)]))
    import importlib

    import fusion_api.app as app_mod
    import fusion_api.settings as settings_mod

    importlib.reload(settings_mod)
    importlib.reload(app_mod)
    from fastapi.testclient import TestClient

    return TestClient(app_mod.app)


def _wait(client, job_id, timeout=300):
    end = time.time() + timeout
    while time.time() < end:
        st = client.get(f"/api/v1/jobs/{job_id}").json()["state"]
        if st["status"] in ("done", "failed", "cancelled"):
            return st
        time.sleep(0.5)
    raise TimeoutError


def test_system_and_paths(client, test_set):
    assert client.get("/api/v1/health").json()["ok"]
    sysinfo = client.get("/api/v1/system").json()
    assert "hardware" in sysinfo and "profile" in sysinfo
    listing = client.get("/api/v1/fs/list", params={"path": str(test_set)}).json()
    assert any(e["name"] == "movie_hindi.mkv" for e in listing["entries"])
    assert client.get("/api/v1/fs/list", params={"path": "/etc"}).status_code == 403


def test_inspect_and_fusion_job_with_clips(client, test_set, tmp_path):
    info = client.post("/api/v1/media/inspect", json={"path": str(test_set / "movie_tamil.mkv")}).json()
    assert info["tracks"][1]["channels"] == 8
    spec = {"inputs": [{"file": str(test_set / "movie_hindi.mkv"), "track": 1, "role": "dialogue"},
                       {"file": str(test_set / "movie_tamil.mkv"), "track": 1}],
            "output": {"layout": "7.1", "codec": "flac", "output_dir": str(tmp_path / "out")}}
    job_id = client.post("/api/v1/jobs", json=spec).json()["job_id"]
    st = _wait(client, job_id)
    assert st["status"] == "done", st["error"]
    rep = client.get(f"/api/v1/jobs/{job_id}/report").json()
    assert rep["rebuild"]["blocks"] and rep["qc"]["overall"] in ("pass", "warn")
    clip = client.get(f"/api/v1/jobs/{job_id}/clip", params={"source": "output", "start": 2, "duration": 3})
    assert clip.status_code == 200 and clip.headers["content-type"] == "audio/wav"
    assert client.get(f"/api/v1/jobs/{job_id}/clip", params={"source": "src1", "start": 2}).status_code == 200


def test_extract_task(client, test_set, tmp_path):
    job_id = client.post("/api/v1/media/extract", json={"path": str(test_set / "movie_hindi.mkv"),
                                                         "track_ids": [1], "out_dir": str(tmp_path / "x")}).json()["job_id"]
    st = _wait(client, job_id)
    assert st["status"] == "done" and st["outputs"][0]["file"].endswith(".eac3")
