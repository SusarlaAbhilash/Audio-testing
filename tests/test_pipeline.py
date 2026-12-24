import json
import shutil

import numpy as np
import pytest
import soundfile as sf

from fusion_engine.audio.io import SR, decode_track
from fusion_engine.jobspec import JobSpec
from fusion_engine.mkvtools import inspect
from fusion_engine.pipeline import Pipeline
from fusion_engine.sync import build_edit_map

pytestmark = pytest.mark.skipif(not shutil.which("mkvmerge"), reason="MKVToolNix not installed")


def _decode(test_set, name, tmp_path):
    info = inspect(test_set / f"movie_{name}.mkv")
    t = info.audio()[0]
    return decode_track(info.file, t.stream_index, str(tmp_path / f"{name}.wav"), channels=t.channels,
                        channel_layout=t.channel_layout)


def test_sync_finds_delay_cut_and_pal_speed(test_set, truth, tmp_path):
    target = _decode(test_set, "hindi", tmp_path)
    em, _ = build_edit_map(target, _decode(test_set, "tamil", tmp_path), str(tmp_path))
    assert em.speed_name == "same"
    assert len(em.segments) == 2
    first, second = em.segments
    # Older FFmpeg keeps the E-AC-3 decoder's 256-sample start delay; newer versions trim it.
    true_offset = -truth["hindi"]["delay_s"] * SR
    assert any(abs(first.offset - (true_offset - d)) <= 2 for d in (0, 256)), first.offset
    assert second.offset - first.offset == pytest.approx(truth["hindi"]["cut_len_s"] * SR, abs=2)
    cut_target_s = truth["hindi"]["cut_at_s"] + truth["hindi"]["delay_s"]
    assert second.target_start / SR == pytest.approx(cut_target_s, abs=0.05)

    em2, _ = build_edit_map(target, _decode(test_set, "english", tmp_path), str(tmp_path))
    assert em2.speed_name == "pal_to_film"
    assert em2.speed_fix == "resample"  # old-style PAL: pitch went up with speed


def test_pitch_corrected_pal_is_time_stretched(test_set, truth, tmp_path):
    target = _decode(test_set, "hindi", tmp_path)
    em, _ = build_edit_map(target, _decode(test_set, "german", tmp_path), str(tmp_path))
    assert em.speed_name == "pal_to_film"
    assert em.speed_fix == "timestretch"  # pitch was kept, so only the tempo is undone
    # German has Tamil's timing, so against Hindi it sees the same delay and cut. Time-stretching is not
    # sample-exact (and FFmpeg builds without rubberband fall back to atempo, which smears transients), so
    # check the offsets before and after the cut to 20 ms rather than the exact cut placement.
    first, last = em.segments[0], em.segments[-1]
    true_first = -truth["hindi"]["delay_s"] * SR
    assert any(abs(first.offset - (true_first - d)) <= 0.02 * SR for d in (0, 256)), first.offset
    assert last.offset - first.offset == pytest.approx(truth["hindi"]["cut_len_s"] * SR, abs=0.02 * SR)
    assert len(em.segments) <= 4

def _spec(test_set, tmp_path, **extra):
    d = {
        "inputs": [
            {"file": str(test_set / "movie_hindi.mkv"), "track": 1, "role": "dialogue"},
            {"file": str(test_set / "movie_tamil.mkv"), "track": 1},
            {"file": str(test_set / "movie_english.mkv"), "track": 1},
        ],
        "output": {"layout": "7.1", "codec": "flac", "output_dir": str(tmp_path / "out"),
                   "mux_into": str(test_set / "movie_hindi.mkv")},
    }
    d.update(extra)
    return JobSpec.model_validate(d)


def test_full_job_without_restoration(test_set, tmp_path):
    events = []
    state = Pipeline(_spec(test_set, tmp_path), tmp_path / "job", on_event=events.append).run()
    assert state["status"] == "done", state["error"]
    assert state["stages"]["restore"]["status"] == "skipped"  # checkbox off: normal flow only
    assert state["data"]["qc"]["overall"] in ("pass", "warn")
    audio = next(o["file"] for o in state["outputs"] if o["kind"] == "audio")
    assert sf.info(audio).channels == 8
    mkv = next(o["file"] for o in state["outputs"] if o["kind"] == "mkv")
    tracks = inspect(mkv).tracks
    assert tracks[1].channels == 8 and tracks[1].default
    # By default the MKV carries only the new audio track, not the film's original audio.
    assert len([t for t in tracks if t.type == "audio"]) == 1
    assert any(e["type"] == "job" for e in events)


def test_restoration_preview_makes_ab_files(test_set, tmp_path):
    spec = _spec(test_set, tmp_path, dialogue_restoration={"enabled": True, "model": "dsp",
                                                           "preview_seconds": 8, "preview_start": 2})
    state = Pipeline(spec, tmp_path / "job").run()
    assert state["status"] == "done", state["error"]
    kinds = {o["kind"] for o in state["outputs"]}
    assert {"preview_original", "preview_restored"} <= kinds
    assert state["stages"]["encode"]["status"] == "skipped"


def test_missing_ai_backend_skips_restoration_for_full_film(test_set, tmp_path):
    pytest.importorskip("fusion_engine")
    try:
        import audiosr  # noqa: F401
        pytest.skip("AudioSR installed")
    except ImportError:
        pass
    spec = _spec(test_set, tmp_path, dialogue_restoration={"enabled": True, "model": "audiosr-speech"})
    state = Pipeline(spec, tmp_path / "job").run()
    assert state["status"] == "done"
    assert state["stages"]["restore"]["status"] == "skipped"
    assert any("AI restoration skipped" in w for w in state.get("warnings", []))


def test_resume_skips_finished_stages(test_set, tmp_path):
    job = tmp_path / "job"
    Pipeline(_spec(test_set, tmp_path), job).run()
    st = json.loads((job / "state.json").read_text())
    st["stages"]["mux"]["status"] = "waiting"
    (job / "state.json").write_text(json.dumps(st))
    seen = []
    Pipeline(_spec(test_set, tmp_path), job, on_event=seen.append).run()
    ran = {e["stage"] for e in seen if e["type"] == "stage" and e["status"] == "running"}
    assert ran == {"mux"}


@pytest.mark.parametrize("film,expect_left", [("movie_hindi_panned.mkv", True), ("movie_hindi.mkv", False)])
def test_dialogue_outside_centre_stays_in_its_channel(test_set, tmp_path, film, expect_left):
    """The target's voice panned into the left channel (4-12 s, L 0.6 / C 0.8) comes out in the left channel
    at that level; a film with all dialogue in the centre gets nothing outside it."""
    import soundfile as sf

    spec = JobSpec.model_validate({
        "inputs": [{"file": str(test_set / film), "track": 1, "role": "dialogue"},
                   {"file": str(test_set / "movie_tamil.mkv"), "track": 1}],
        "output": {"layout": "5.1", "codec": "flac", "output_dir": str(tmp_path / "out")},
        "execution": {"keep_working_files": True}})
    st = Pipeline(spec, tmp_path / "job").run()
    assert st["status"] == "done", st["error"]
    side = sf.read(tmp_path / "job" / "dialogue_sides.wav", dtype="float32", always_2d=True)[0]
    dia = sf.read(tmp_path / "job" / "dialogue.wav", dtype="float32", always_2d=True)[0][:, 0]

    def level(a, b, ch=0):
        s0, s1 = int((a + 0.25) * SR), int((b + 0.25) * SR)  # the Hindi track starts 250 ms late
        return float(np.sqrt(np.mean(side[s0:s1, ch] ** 2)) / (np.sqrt(np.mean(dia[s0:s1] ** 2)) + 1e-12))

    if expect_left:
        assert level(5, 11) == pytest.approx(0.75, abs=0.12)
    else:
        assert level(5, 11) < 0.05
    # not panned there; right and surrounds: no voice (0.05 = -26 dB re the centre voice: inaudible stray
    # matches tolerated, as codec versions differ slightly)
    assert level(1, 3.5) < 0.05
    assert max(level(0, 14, ch) for ch in (1, 4, 5)) < 0.05


def test_dts_source(test_set, tmp_path):
    """A DTS 5.1 track is recognised, scored and used as the music-and-effects source."""
    from fusion_engine.mkvtools import inspect

    t = inspect(str(test_set / "movie_tamil_dts.mkv")).audio()[0]
    assert t.codec == "DTS" and t.channels == 6
    spec = JobSpec.model_validate({
        "inputs": [{"file": str(test_set / "movie_hindi.mkv"), "track": 1, "role": "dialogue"},
                   {"file": str(test_set / "movie_tamil_dts.mkv"), "track": 1}],
        "output": {"layout": "5.1", "codec": "flac", "output_dir": str(tmp_path / "out")}})
    st = Pipeline(spec, tmp_path / "job").run()
    assert st["status"] == "done", st["error"]
    scores = st["data"]["scores"]
    assert scores["src1"]["score"] > scores["src0"]["score"]  # DTS 1509 kbps beats E-AC-3 192 kbps


def test_cross_mix_truehd_dialogue_with_dts_effects(test_set, tmp_path):
    """Dolby TrueHD dialogue track + music and effects taken from a DTS track: the result follows the main
    (TrueHD) track and is written as a real, lossless TrueHD track in the MKV."""
    from fusion_engine.mkvtools import inspect

    main = str(test_set / "movie_hindi_truehd.mkv")
    assert inspect(main).audio()[0].codec == "TrueHD"
    spec = JobSpec.model_validate({
        "inputs": [{"file": main, "track": 1, "role": "dialogue"},
                   {"file": str(test_set / "movie_tamil_dts.mkv"), "track": 1}],
        "me_source": 1,
        "output": {"layout": "5.1", "codec": "match", "output_dir": str(tmp_path / "out"), "mux_into": main}})
    st = Pipeline(spec, tmp_path / "job").run()
    assert st["status"] == "done", st["error"]
    assert st["data"]["format"]["codec"] == "truehd"
    audio = next(o["file"] for o in st["outputs"] if o["kind"] == "audio")
    assert audio.endswith(".thd")
    rb = json.loads((tmp_path / "job" / "rebuild_report.json").read_text())
    assert "movie_tamil_dts.mkv" in rb["quality_source"]  # effects from the DTS track, as chosen
    mkv = next(o["file"] for o in st["outputs"] if o["kind"] == "mkv")
    assert inspect(mkv).audio()[0].codec == "TrueHD"


def test_follow_dts_track_gives_lossless_flac(test_set, tmp_path):
    spec = JobSpec.model_validate({
        "inputs": [{"file": str(test_set / "movie_hindi.mkv"), "track": 1, "role": "dialogue"},
                   {"file": str(test_set / "movie_tamil_dts.mkv"), "track": 1}],
        "output": {"layout": "5.1", "codec": "match", "follow_input": 1, "output_dir": str(tmp_path / "out")}})
    st = Pipeline(spec, tmp_path / "job").run()
    assert st["status"] == "done", st["error"]
    assert st["data"]["format"]["codec"] == "flac" and st["data"]["format"]["source_codec"] == "DTS"
