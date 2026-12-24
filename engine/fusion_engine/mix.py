"""Final mix: M&E bed + dialogue in the centre, level-matched to the original target track."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pyloudnorm as pyln

from .audio.io import SR, AudioReader, AudioWriter, DecodedTrack, write_meta_for
from .layouts import DOWNMIX_STEREO, LAYOUTS, Layout


def _stereo(x: np.ndarray, layout: Layout) -> np.ndarray:
    M = np.array([DOWNMIX_STEREO.get(c, (0.5, 0.5)) for c in layout.channels], np.float32)
    return x @ M


def loudness(track: DecodedTrack, probes: int = 60, seconds: float = 3.0) -> float:
    """Approximate integrated loudness (LUFS) of a long file from evenly spread excerpts."""
    meter = pyln.Meter(SR)
    n = int(seconds * SR)
    with AudioReader(track) as r:
        starts = np.linspace(0, max(0, r.frames - n), probes).astype(int)
        x = np.concatenate([_stereo(r.read(int(s), n), r.layout) for s in starts])
    try:
        return float(meter.integrated_loudness(x))
    except ValueError:
        return float("-inf")


def mix(bed: DecodedTrack, dialogue: DecodedTrack, target: DecodedTrack, out_path: str, *,
        block_s: float = 20.0, on_progress: Callable[[float, str], None] | None = None,
        sides: DecodedTrack | None = None) -> dict:
    """bed + centre dialogue (+ dialogue found in other channels, same channels), loudness matched."""
    layout = LAYOUTS[bed.layout]
    n = int(block_s * SR)
    tmp = out_path + ".unlevelled.wav"
    peak = 0.0
    rs = AudioReader(sides) if sides is not None else None
    with AudioReader(bed) as rb, AudioReader(dialogue) as rd, AudioWriter(tmp, layout.count) as w:
        for s in range(0, rb.frames, n):
            k = min(n, rb.frames - s)
            x = rb.read(s, k)
            d = rd.read(s, k)[:, 0]
            if rs is not None:
                x = x + rs.read(s, k)
            if layout.has("C"):
                x[:, layout.index("C")] += d
            else:
                x[:, layout.index("L")] += d * 0.7071
                x[:, layout.index("R")] += d * 0.7071
            peak = max(peak, float(np.abs(x).max()))
            w.write(x)
            if on_progress:
                on_progress(min(50.0, (s + k) / rb.frames * 50), "Mixing")
    if rs is not None:
        rs.close()
    mixed = write_meta_for(tmp, layout.name, bed.frames)
    l_target, l_mix = loudness(target), loudness(mixed)
    gain_db = (l_target - l_mix) if np.isfinite(l_target) and np.isfinite(l_mix) else 0.0
    gain = 10 ** (gain_db / 20)
    # Never clip: keep the sample peak below -1 dBFS.
    if peak * gain > 0.891:
        gain = 0.891 / max(peak, 1e-9)
    with AudioReader(mixed) as r, AudioWriter(out_path, layout.count) as w:
        for s in range(0, r.frames, n):
            w.write(r.read(s, min(n, r.frames - s)) * gain)
            if on_progress:
                on_progress(50 + min(50.0, (s + n) / r.frames * 50), "Matching loudness")
    import os

    os.remove(tmp)
    for side in (tmp + ".json",):
        if os.path.exists(side):
            os.remove(side)
    write_meta_for(out_path, layout.name, bed.frames)
    return {"target_lufs": round(l_target, 2), "mix_lufs_before": round(l_mix, 2),
            "gain_db": round(20 * np.log10(gain), 2), "peak_dbfs": round(20 * np.log10(max(peak * gain, 1e-9)), 2)}
