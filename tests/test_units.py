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
