import numpy as np
import pytest

from fusion_engine.jobspec import JobSpec
from fusion_engine.layouts import LAYOUTS, normalise_source_channels
from fusion_engine.mkvtools import drift_from_two_points
from fusion_engine.rebuild import fold_matrix, shared_estimate
from fusion_engine.sync import gcc_phat, xcorr_peak


def test_restoration_is_off_by_default():
    spec = JobSpec(inputs=[{"file": "a.mkv", "track": 1}])
    assert spec.dialogue_restoration.enabled is False
    assert spec.output.layout == "7.1"
    assert spec.output.codec == "flac"
    assert spec.separation.enabled is False  # neural centre clean-up is opt-in too


def test_only_one_dialogue_input():
    with pytest.raises(ValueError):
        JobSpec(inputs=[{"file": "a", "track": 1, "role": "dialogue"}, {"file": "b", "track": 1, "role": "dialogue"}])


def test_51_back_surrounds_are_normalised():
    layout, order = normalise_source_channels(["FL", "FR", "FC", "LFE", "BL", "BR"])
    assert layout.name == "5.1"
    assert order == [0, 1, 2, 3, 4, 5]


def test_fold_71_to_51_keeps_energy_per_side():
    M = fold_matrix(LAYOUTS["7.1"], LAYOUTS["5.1"])
    sl = LAYOUTS["5.1"].index("SL")
    assert M[sl, LAYOUTS["7.1"].index("SL")] == pytest.approx(0.7071, abs=1e-3)
    assert M[sl, LAYOUTS["7.1"].index("BL")] == pytest.approx(0.7071, abs=1e-3)
    assert fold_matrix(LAYOUTS["5.1"], LAYOUTS["7.1"]) is None


def test_drift_from_two_points():
    delay, stretch = drift_from_two_points(0, 100, 3600, 460)  # gap grows 360 ms over an hour
    assert delay == pytest.approx(100)
    assert stretch == pytest.approx(1.0001)


def test_xcorr_and_gcc_find_known_lags():
    rng = np.random.default_rng(0)
    a = rng.standard_normal(4000)
    b = np.concatenate([np.zeros(37), a])[:4000]
    assert xcorr_peak(a, b)[0] == 37
    assert gcc_phat(a, b, 0, 100) == pytest.approx(37, abs=0.05)


def test_shared_estimate_keeps_common_sound_and_drops_one_off_dialogue():
    rng = np.random.default_rng(1)
    common = (rng.standard_normal((64, 50)) + 1j * rng.standard_normal((64, 50))).astype(np.complex64)
    dialogue = np.zeros_like(common)
    dialogue[10:20] = 5.0  # strong dialogue in one version only
    est = shared_estimate(common + dialogue, [common, common * 1.0])
    assert np.allclose(est[10:20], np.abs(common[10:20]), rtol=0.05)


def test_neural_separation_trigger():
    """The neural separator is only consulted where the versions' centre channels disagree."""
    from fusion_engine import rebuild

    agree = np.ones((10, 10))
    X = np.ones((2, 10, 10), dtype=complex)
    assert rebuild._disagreement(X, agree) == pytest.approx(0.0)
    assert rebuild._disagreement(X, np.zeros((10, 10))) > rebuild.SEP_NEED


def test_remote_config_from_file(tmp_path, monkeypatch):
    import json as _json

    from fusion_engine.remote import RemoteClient, RemoteError, load_config

    monkeypatch.delenv("FUSION_REMOTE_URL", raising=False)
    assert load_config(tmp_path) is None
    (tmp_path / "remote.json").write_text(_json.dumps({"url": "http://box:8000/", "token": "t"}))
    assert load_config(tmp_path) == {"url": "http://box:8000", "token": "t"}
    monkeypatch.setenv("FUSION_REMOTE_URL", "http://other:1")
    assert load_config(tmp_path)["url"] == "http://other:1"
    with pytest.raises(RemoteError):
        RemoteClient("ftp://nope")
    with pytest.raises(RemoteError) as e:
        RemoteClient("http://127.0.0.1:9", timeout=2).health()
    assert e.value.code == "remote_unreachable"


@pytest.mark.parametrize("profile,codec,spatial", [
    ("DTS", "DTS", None), ("DTS-ES", "DTS-ES", None), ("DTS 96/24", "DTS 96/24", None),
    ("DTS-HD HRA", "DTS-HD HRA", None), ("DTS-HD MA", "DTS-HD MA", None),
    ("DTS-HD MA + DTS:X", "DTS-HD MA", "DTS:X"), ("DTS-HD MA + DTS:X IMAX", "DTS-HD MA", "DTS:X IMAX"),
    ("DTS Express", "DTS Express", None),
])
def test_dts_profiles(profile, codec, spatial):
    from fusion_engine.mkvtools.inspect import _readable_codec, _spatial

    s = {"codec_name": "dts", "profile": profile}
    assert _readable_codec(s) == codec
    assert _spatial(s) == spatial
    assert _spatial({"codec_name": "eac3", "profile": "Dolby Digital Plus + Dolby Atmos"}) == "Atmos"
    assert _spatial({"codec_name": "truehd", "profile": "Dolby TrueHD + Dolby Atmos"}) == "Atmos"


def test_dts_scores_fairly_against_ac3():
    from fusion_engine.analyze import _codec_points

    assert _codec_points("DTS-HD MA", None, 8)[0] == 60.0  # lossless
    assert _codec_points("DTS", 1509, 6)[0] == pytest.approx(50.0)  # full-rate DTS: top lossy score
    assert _codec_points("DTS", 768, 6)[0] == pytest.approx(40.0)  # half-rate DTS
    assert _codec_points("AC-3", 640, 6)[0] == pytest.approx(50.0)
    assert _codec_points("DTS", 768, 6)[0] < _codec_points("AC-3", 640, 6)[0]


def test_dts_es_61_decodes_to_71(tmp_path):
    """6.1 (back-centre surround) becomes 7.1 with the back centre split equally to both back surrounds."""
    import subprocess

    import soundfile as sf

    from fusion_engine.audio.io import SR, decode_track

    n = SR * 2
    t = np.arange(n) / SR
    # FFmpeg 6.1 order: FL FR FC LFE BC SL SR
    x = np.stack([0.1 * (k + 1) * np.sin(2 * np.pi * (200 + 100 * k) * t) for k in range(7)], axis=1)
    wav = tmp_path / "in61.wav"
    sf.write(wav, x.astype(np.float32), SR, subtype="FLOAT")
    src = tmp_path / "in61.flac"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-af", "channelmap=channel_layout=6.1",
                    "-c:a", "flac", str(src)], check=True)
    tr = decode_track(str(src), 0, str(tmp_path / "out.wav"), channels=7, channel_layout="6.1")
    assert tr.layout == "7.1"
    y = sf.read(tmp_path / "out.wav", dtype="float32")[0]
    # 7.1 order: L R C LFE BL BR SL SR
    for out_c, in_c, g in ((0, 0, 1), (1, 1, 1), (2, 2, 1), (3, 3, 1), (4, 4, 0.7071), (5, 4, 0.7071),
                           (6, 5, 1), (7, 6, 1)):
        assert np.allclose(y[1000:-1000, out_c], g * x[1000:-1000, in_c], atol=2e-3), out_c


def test_match_format_follows_the_main_track():
    from fusion_engine.encode import family, match_format

    assert family("TrueHD") == "dolby" and family("DTS-HD MA") == "dts" and family("FLAC") == "other"
    assert match_format("TrueHD", None, 6)[0] == "truehd"
    assert match_format("TrueHD", None, 8)[0] == "flac"  # free TrueHD encoder stops at 5.1
    assert match_format("E-AC-3", 192, 6)[:2] == ("eac3", 640)
    assert match_format("E-AC-3", 1024, 6)[:2] == ("eac3", 1024)
    assert match_format("AC-3", 448, 6)[:2] == ("ac3", 640)
    codec, _, note = match_format("DTS-HD MA", None, 8)
    assert codec == "flac" and "licensed DTS" in note
    assert match_format("DTS", 1509, 6)[0] == "flac"
