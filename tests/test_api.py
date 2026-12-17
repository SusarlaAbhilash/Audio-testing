import os
import shutil
import time
from pathlib import Path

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


def test_autosync_and_preview(client, test_set, tmp_path):
    hin, tam = str(test_set / "movie_hindi.mkv"), str(test_set / "movie_tamil.mkv")
    r = client.post("/api/v1/media/autosync", json={"reference": {"file": hin, "id": 1},
                                                     "track": {"file": tam, "id": 1}, "seconds": 30})
    assert r.status_code == 200, r.text
    d = r.json()
    # Tamil starts 250 ms earlier than Hindi, so it needs ~+250 ms (plus any decoder delay).
    assert 240 <= d["delay_ms"] <= 262, d
    r = client.post("/api/v1/media/preview", json={"video": {"file": hin, "id": 0},
                                                    "audio": {"file": tam, "id": 1},
                                                    "start_s": 5, "duration_s": 4, "delay_ms": d["delay_ms"]})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "video/mp4" and len(r.content) > 10_000


@pytest.fixture()
def server(tmp_path, test_set, monkeypatch):
    monkeypatch.setenv("FUSION_SERVER", "1")
    monkeypatch.setenv("FUSION_API_TOKEN", "tok")
    return _client(tmp_path / "srv", test_set, monkeypatch)


def _client(root, test_set, monkeypatch):
    monkeypatch.setenv("FUSION_JOBS_DIR", str(root / "jobs"))
    monkeypatch.setenv("FUSION_MEDIA_ROOTS", str(root / "media"))
    (root / "media").mkdir(parents=True, exist_ok=True)
    import importlib

    import fusion_api.app as app_mod
    import fusion_api.settings as settings_mod

    importlib.reload(settings_mod)
    importlib.reload(app_mod)
    from fastapi.testclient import TestClient

    return TestClient(app_mod.app)


def test_server_upload_restore_and_download(server, test_set, tmp_path):
    h = {"Authorization": "Bearer tok"}
    assert server.get("/api/v1/system").status_code == 401
    # Upload twice with the same name: the second must not overwrite the first.
    paths = []
    for _ in range(2):
        with open(test_set / "movie_hindi.mkv", "rb") as fh:
            r = server.post("/api/v1/uploads", files={"file": ("movie.mkv", fh)}, headers=h)
        assert r.status_code == 200, r.text
        paths.append(r.json()["path"])
    assert paths[0] != paths[1]
    assert server.post("/api/v1/media/inspect", json={"path": paths[0]}, headers=h).status_code == 200

    # Hybrid server side: restore a mono dialogue stem with the built-in model and download it.
    import subprocess

    stem = tmp_path / "dia.flac"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(test_set / "movie_hindi.mkv"), "-t", "6",
                    "-af", "pan=mono|c0=FC", "-c:a", "flac", str(stem)], check=True)
    with open(stem, "rb") as fh:
        up = server.post("/api/v1/uploads", files={"file": ("dia.flac", fh)}, headers=h).json()["path"]
    r = server.post("/api/v1/remote/restore", json={"path": up, "model": "dsp"}, headers=h)
    assert r.status_code == 200, r.text
    job = r.json()["job_id"]
    end = time.time() + 120
    while (st := server.get(f"/api/v1/jobs/{job}", headers=h).json()["state"])["status"] not in ("done", "failed"):
        assert time.time() < end
        time.sleep(0.3)
    assert st["status"] == "done", st["error"]
    i = next(i for i, o in enumerate(st["outputs"]) if o["kind"] == "restored")
    f = server.get(f"/api/v1/jobs/{job}/file?index={i}", headers=h)
    assert f.status_code == 200 and f.content[:4] == b"fLaC"


def test_cleanup_keeps_job_page_working(client, test_set, tmp_path):
    """After the working audio is removed, compare clips come from the films and match the earlier ones."""
    import io

    import numpy as np
    import soundfile as sf

    spec = {"inputs": [{"file": str(test_set / "movie_hindi.mkv"), "track": 1, "role": "dialogue"},
                       {"file": str(test_set / "movie_tamil.mkv"), "track": 1}],
            "output": {"layout": "7.1", "codec": "flac", "output_dir": str(tmp_path / "out")},
            "execution": {"keep_working_files": True}}
    jid = client.post("/api/v1/jobs", json=spec).json()["job_id"]
    end = time.time() + 600
    while (st := client.get(f"/api/v1/jobs/{jid}").json()["state"])["status"] in ("queued", "running"):
        assert time.time() < end
        time.sleep(0.5)
    assert st["status"] == "done", st["error"]
    assert "cleaned" not in st["data"]  # kept, as asked

    def clip(src):
        r = client.get(f"/api/v1/jobs/{jid}/clip", params={"source": src, "start": 4, "duration": 3})
        assert r.status_code == 200, r.text
        return sf.read(io.BytesIO(r.content))[0]

    before = {s: clip(s) for s in ("output", "original", "src1")}
    r = client.post(f"/api/v1/jobs/{jid}/cleanup").json()
    assert r["freed_bytes"] > 10_000_000
    st = client.get(f"/api/v1/jobs/{jid}").json()["state"]
    assert st["data"]["cleaned"]["bytes"] == r["freed_bytes"]
    assert all(Path(o["file"]).exists() for o in st["outputs"])  # finished files untouched
    for s, a in before.items():
        b = clip(s)
        n = min(len(a), len(b))
        x, y = a[:n].mean(1), b[:n].mean(1)
        # Seeking inside an MKV is exact only to its 1 ms timestamps, so allow up to 0.5 ms (24 samples).
        lag = int(np.argmax(np.correlate(y, x[480:n - 480], "valid"))) - 480
        assert abs(lag) <= 24, (s, lag)
        c = float(np.corrcoef(x[480:n - 480], y[480 + lag:n - 480 + lag])[0, 1])
        assert c > 0.95, (s, c)
