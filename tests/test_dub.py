"""AI dubbing: the whole job with stand-in models on a synthetic 5.1 film (no downloads)."""

from __future__ import annotations

import os

import numpy as np
import pytest
import soundfile as sf
from dub_fakes import CH, LINES, FakeBackends, FakeVoice, RangeASR, band, estimate_f0, make_film

from fusion_engine.audio.io import SR
from fusion_engine.dub.audio import active_rms, plan_length
from fusion_engine.dub.pipeline import DubPipeline, load_lines, save_lines, to_srt
from fusion_engine.dub.spec import DubSpec
from fusion_engine.dub.telugu import clean_for_speech, count_aksharas, number_to_telugu


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    d = tmp_path_factory.mktemp("dubfilm")
    mkv, me, dlg = make_film(d)
    return d, mkv, me + dlg


def _spec(mkv, out, **kw):
    base = {"input": {"file": str(mkv), "track": 1},
            "output": {"codec": "flac", "output_dir": str(out)}, "keep_working_files": True}
    base.update(kw)
    return DubSpec.model_validate(base)


def _sl(a, b):
    return slice(int(a * SR), int(b * SR))


def test_telugu_text():
    assert number_to_telugu(250) == "రెండు వందల యాభై"
    assert number_to_telugu(2500) == "రెండు వేల ఐదు వందలు"
    assert number_to_telugu(100000) == "లక్ష"
    assert "యాభై శాతం" in clean_for_speech("50%")
    assert count_aksharas("నమస్కారం") == 4  # న మ స్కా రం


def test_plan_length_limits():
    t, note = plan_length(2.0, 3.0, 3.4, 1.25, 0.85)
    assert t == pytest.approx(2.0 / 0.85) and note == "ok"  # slowed at most to 0.85
    t, note = plan_length(5.0, 3.0, 3.4, 1.25, 0.85)
    assert t == pytest.approx(4.0) and note == "too_long"  # sped up at most 1.25x, overruns
    t, note = plan_length(3.2, 3.0, 3.4, 1.25, 0.85)
    assert t == pytest.approx(3.2) and note == "ok"


def test_full_dub_keeps_effects_voices_and_channels(film, tmp_path):
    d, mkv, x = film
    spec = _spec(mkv, tmp_path / "out", mode="auto", output={"codec": "flac", "output_dir": str(tmp_path / "out"),
                                                              "mux_into": str(mkv)})
    st = DubPipeline(spec, tmp_path / "job", backends=FakeBackends()).run()
    assert st["status"] == "done", st["error"]
    assert st["data"]["dialogue_channels"] == ["L", "R", "C", "SL", "SR"]  # every channel but LFE
    kinds = {o["kind"] for o in st["outputs"]}
    assert {"audio", "mkv", "subtitles", "stem_me", "stem_telugu_dialogue"} <= kinds
    lines = load_lines(tmp_path / "job")
    assert [(ln.start, ln.end) for ln in lines] == [(a, b) for a, b, _, _ in LINES]  # numbered, original times
    assert [ln.speaker for ln in lines] == ["S1", "S2", "S1", "S2", "S1", "S2"]  # told apart by voice
    y = sf.read(tmp_path / "job" / "final.wav", dtype="float32")[0]
    assert np.abs(x[:, 3] - y[:, 3]).max() < 1e-5  # LFE untouched
    # outside the dubbed lines (and their 0.1 s margins) every channel is exactly the original
    outside = np.ones(len(x), bool)
    for ln in lines:
        outside[int((ln.start - 0.15) * SR):int((max(ln.end, ln.start + ln.fit["final_s"]) + 0.15) * SR)] = False
    assert np.abs(x[outside] - y[outside]).max() < 1e-5
    for ln, (a, b, f0, g) in zip(lines, LINES, strict=True):
        t = y[_sl(ln.start, ln.start + ln.fit["final_s"])]
        main = int(np.argmax(g))
        assert estimate_f0(band(t[:, main])) == pytest.approx(f0, rel=0.05)  # the same actor's voice
        for c in (0, 1, 2, 4, 5):  # each voice back in its own channels at its own level, nowhere else
            orig = active_rms(band(x[_sl(a, b), c]))
            dub = active_rms(band(t[:, c]))
            assert dub == pytest.approx(orig, rel=0.1, abs=3e-3), (ln.id, CH[c], orig, dub)
    # background chatter in the right surround during line 5 (its actor is in C and SL) stays untouched
    assert lines[4].levels[5] == 0 and lines[4].levels[4] > 0 and lines[4].levels[2] > 0
    assert np.abs(x[_sl(24.0, 30.0), 5] - y[_sl(24.0, 30.0), 5]).max() < 1e-5
    # after a short Telugu line ends, the original voice is gone too (line 2: 7.0-9.5 s)
    ln2 = lines[1]
    after = y[_sl(ln2.start + ln2.fit["final_s"] + 0.05, 9.45), 2]
    assert active_rms(band(after)) < 0.1 * active_rms(band(x[_sl(7.0, 9.5), 2]))
    assert "-->" in to_srt(lines)


def test_review_pause_edit_and_rebuild(film, tmp_path):
    d, mkv, _ = film
    spec = _spec(mkv, tmp_path / "out", mode="review")
    p = DubPipeline(spec, tmp_path / "job", backends=FakeBackends())
    st = p.run()
    assert st["status"] == "review"
    assert st["stages"]["voice"]["status"] == "waiting"
    lines = load_lines(tmp_path / "job")
    assert all(ln.telugu for ln in lines)
    lines[2].telugu, lines[2].edited = "ఇది నేను మార్చిన వాక్యం.", True
    lines[0].keep_original = True  # e.g. a song: not dubbed, left exactly as it was
    save_lines(tmp_path / "job", lines)
    p.mark_for_rebuild()
    FakeVoice.calls = []
    st = DubPipeline(spec, tmp_path / "job", backends=FakeBackends()).run()
    assert st["status"] == "done", st["error"]
    assert len(FakeVoice.calls) == len(LINES) - 1
    y = sf.read(tmp_path / "job" / "final.wav", dtype="float32")[0]
    x = sf.read(d / "film.wav", dtype="float32")[0]
    assert np.abs(x[_sl(1.5, 5.5)] - y[_sl(1.5, 5.5)]).max() < 1e-5  # the kept line is the original
    # a second edit re-voices only that line
    lines = load_lines(tmp_path / "job")
    lines[4].telugu, lines[4].edited = "ఇంకో మార్పు, ఇది కూడా.", True
    save_lines(tmp_path / "job", lines)
    p = DubPipeline(spec, tmp_path / "job", backends=FakeBackends())
    p.mark_for_rebuild()
    FakeVoice.calls = []
    st = p.run()
    assert st["status"] == "done", st["error"]
    assert FakeVoice.calls == [clean_for_speech("ఇంకో మార్పు, ఇది కూడా.")]


def test_range_dubs_only_that_part(film, tmp_path):
    d, mkv, x = film
    spec = _spec(mkv, tmp_path / "out", mode="auto", range={"start_s": 10.0, "end_s": 30.0})
    st = DubPipeline(spec, tmp_path / "job", backends=FakeBackends(RangeASR(10.0, 30.0))).run()
    assert st["status"] == "done", st["error"]
    lines = load_lines(tmp_path / "job")
    assert [ln.start for ln in lines] == [12.0, 17.0, 25.0]
    y = sf.read(tmp_path / "job" / "final.wav", dtype="float32")[0]
    for a, b in ((0, 10.0), (30.0, 40.0)):  # outside the range: the original, untouched
        assert np.abs(x[_sl(a, b)] - y[_sl(a, b)]).max() < 1e-5
    assert "(part)" in st["outputs"][0]["file"]


def test_dub_api_review_edit_apply_cleanup(film, tmp_path, monkeypatch):
    import importlib
    import time

    from fastapi.testclient import TestClient

    import fusion_engine.dub.pipeline as dp

    d, mkv, _ = film
    monkeypatch.setattr(dp, "Backends", FakeBackends)
    monkeypatch.setenv("FUSION_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("FUSION_MEDIA_ROOTS", os.pathsep.join([str(d), str(tmp_path)]))
    import fusion_api.app as app_mod
    import fusion_api.settings as settings_mod

    importlib.reload(settings_mod)
    importlib.reload(app_mod)
    c = TestClient(app_mod.app)

    def wait(jid, until):
        end = time.time() + 300
        while (st := c.get(f"/api/v1/jobs/{jid}").json()["state"])["status"] not in until:
            assert st["status"] not in ("failed",), st["error"]
            assert time.time() < end
            time.sleep(0.3)
        return st

    body = {"input": {"file": str(mkv), "track": 1}, "mode": "review",
            "output": {"codec": "flac", "output_dir": str(tmp_path / "out"), "mux_into": str(mkv)}}
    jid = c.post("/api/v1/dub", json=body).json()["job_id"]
    assert wait(jid, ("review",))["status"] == "review"
    r = c.get(f"/api/v1/jobs/{jid}/lines").json()
    assert len(r["lines"]) == len(LINES) and set(r["speakers"]) == {"S1", "S2"}
    assert c.patch(f"/api/v1/jobs/{jid}/lines/2", json={"telugu": "నేను మార్చాను."}).json()["edited"] is True
    assert c.patch(f"/api/v1/jobs/{jid}/speakers/S1", json={"name": "Hero"}).json()["name"] == "Hero"
    assert c.patch(f"/api/v1/jobs/{jid}/lines/2", json={"speaker": "S9"}).status_code == 400
    orig = c.get(f"/api/v1/jobs/{jid}/lines/1/audio", params={"which": "original"})
    assert orig.status_code == 200 and orig.content[:4] == b"RIFF"
    assert c.get(f"/api/v1/jobs/{jid}/lines/1/audio").status_code == 404  # not voiced yet
    assert c.post(f"/api/v1/jobs/{jid}/apply").json()["ok"]
    st = wait(jid, ("done",))
    assert {o["kind"] for o in st["outputs"]} >= {"audio", "mkv", "subtitles"}
    assert c.get(f"/api/v1/jobs/{jid}/lines/1/audio").status_code == 200
    # free space, then edit again: the lines, voices and music-and-effects must still be enough
    # finished jobs clean up by themselves, keeping what later edits need
    assert st["data"]["cleaned"]["bytes"] > 1_000_000
    job_dir = tmp_path / "jobs" / jid
    assert (job_dir / "dialogue.flac").exists() and not (job_dir / "src.wav").exists()
    assert len(list((job_dir / "voices").glob("*.wav"))) == len(LINES)
    assert c.post(f"/api/v1/jobs/{jid}/cleanup").json()["freed_bytes"] >= 0
    assert c.get(f"/api/v1/jobs/{jid}/lines/3/audio", params={"which": "original"}).status_code == 200
    c.patch(f"/api/v1/jobs/{jid}/lines/3", json={"telugu": "మళ్ళీ మార్చాను, సరేనా?"})
    assert c.post(f"/api/v1/jobs/{jid}/apply").json()["ok"]
    st = wait(jid, ("done",))
    assert any(o["kind"] == "mkv" for o in st["outputs"])
