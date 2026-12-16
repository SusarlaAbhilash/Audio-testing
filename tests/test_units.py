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
