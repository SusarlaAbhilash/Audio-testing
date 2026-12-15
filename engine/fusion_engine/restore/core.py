from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr
from scipy.signal import butter, sosfiltfilt

from ..audio.io import SR, AudioReader, AudioWriter, DecodedTrack, write_meta_for


class RestoreUnavailable(RuntimeError):
    """The chosen restoration backend is not installed or cannot run here."""


# ---------------------------------------------------------------- analysis

def detect_cutoff(x: np.ndarray, sr: int = SR) -> float:
    """Highest frequency where speech still has real energy (the codec's cut-off)."""
    n = 4096
    if len(x) < n * 4:
        return sr / 2
    frames = np.lib.stride_tricks.sliding_window_view(x, n)[:: n // 2]
    energy = (frames ** 2).mean(axis=1)
    active = frames[energy > np.percentile(energy, 60)]
    if len(active) == 0:
        return sr / 2
    spec = (np.abs(np.fft.rfft(active * np.hanning(n), axis=1)) ** 2).mean(axis=0)
    freqs = np.fft.rfftfreq(n, 1 / sr)
    db = 10 * np.log10(spec + 1e-20)
    ref = db[(freqs > 2000) & (freqs < 4000)].mean()
    smooth = np.convolve(db, np.ones(16) / 16, mode="same")
    above = np.where((smooth > ref - 40) & (freqs > 3000))[0]
    return float(freqs[above[-1]]) if len(above) else sr / 2


def voice_regions(x: np.ndarray, sr: int = SR, pad_s: float = 0.3, min_s: float = 0.4) -> list[tuple[int, int]]:
    """Speech regions by frame energy (dialogue stems have little else in them)."""
    hop = int(0.02 * sr)
    if len(x) < hop:
        return []
    e = np.sqrt(np.convolve(x ** 2, np.ones(hop) / hop, mode="same")[::hop])
    thr = max(1e-4, np.percentile(e, 95) * 0.05)
    act = e > thr
    regions = []
    i = 0
    while i < len(act):
        if act[i]:
            j = i
            while j < len(act) and act[j]:
                j += 1
            a, b = max(0, (i * hop) - int(pad_s * sr)), min(len(x), j * hop + int(pad_s * sr))
            if b - a >= int(min_s * sr):
                if regions and a <= regions[-1][1]:
                    regions[-1] = (regions[-1][0], b)
                else:
                    regions.append((a, b))
            i = j
        else:
            i += 1
    return regions


# ---------------------------------------------------------------- backends

def _dsp_backend(x: np.ndarray, cutoff: float) -> np.ndarray:
    """Harmonic excitation: create the missing band from the octave below the cut-off."""
    if cutoff >= SR / 2 - 500:
        return x
    lo = max(1000.0, cutoff / 2)
    band = sosfiltfilt(butter(4, [lo, cutoff * 0.98], btype="band", fs=SR, output="sos"), x)
    gen = np.abs(band) - np.mean(np.abs(band))  # rectifying creates harmonics above the band
    hp = sosfiltfilt(butter(6, cutoff, btype="high", fs=SR, output="sos"), gen)
    # Level: roughly continue the spectral slope (about -9 dB relative to the band below).
    g = 0.35 * (np.std(band) + 1e-9) / (np.std(hp) + 1e-9)
    return x + g * hp


def _audiosr_backend(x: np.ndarray) -> np.ndarray:
    try:
        import audiosr  # type: ignore
        import torch  # type: ignore
    except ImportError as exc:
        raise RestoreUnavailable(
            'AudioSR is not installed. Run: pip install "audio-fusion[restore-audiosr]"'
        ) from exc
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = audiosr.build_model(model_name="speech", device=device)
    chunk = int(5.12 * SR)
    out = np.zeros_like(x)
    with tempfile.TemporaryDirectory() as td:
        for s in range(0, len(x), chunk):
            seg = x[s : s + chunk]
            p = str(Path(td) / f"c{s}.wav")
            sf.write(p, seg, SR, subtype="FLOAT")
            y = audiosr.super_resolution(model, p, seed=42, guidance_scale=3.5, ddim_steps=50)
            y = np.asarray(y, dtype=np.float32).reshape(-1)[: len(seg)]
            out[s : s + len(y)] = y
    return out


def _resemble_backend(x: np.ndarray) -> np.ndarray:
    try:
        import torch  # type: ignore
        from resemble_enhance.enhancer.inference import enhance  # type: ignore
    except ImportError as exc:
        raise RestoreUnavailable(
            'Resemble Enhance is not installed. Run: pip install "audio-fusion[restore-resemble]"'
        ) from exc
    device = "cuda" if torch.cuda.is_available() else "cpu"
    wav, new_sr = enhance(torch.from_numpy(x), SR, device, nfe=32, solver="midpoint", lambd=0.1, tau=0.5)
    y = wav.cpu().numpy().astype(np.float32)
    if new_sr != SR:
        y = soxr.resample(y, new_sr, SR, quality="VHQ")
    return y[: len(x)] if len(y) >= len(x) else np.pad(y, (0, len(x) - len(y)))


def ensure_backend(model: str) -> None:
    """Fail early, before any processing, if an AI backend is not installed."""
    module = {"audiosr-speech": "audiosr", "resemble-enhance": "resemble_enhance"}.get(model)
    if module is None:
        return
    import importlib.util

    if importlib.util.find_spec(module) is None:
        extra = "restore-audiosr" if module == "audiosr" else "restore-resemble"
        raise RestoreUnavailable(f'{model} is not installed. Run: pip install "audio-fusion[{extra}]"')


BACKENDS: dict[str, Callable[..., np.ndarray]] = {
    "dsp": _dsp_backend,
    "audiosr-speech": lambda x, cutoff: _audiosr_backend(x),
    "resemble-enhance": lambda x, cutoff: _resemble_backend(x),
}


# ---------------------------------------------------------------- band handling

def _split(x: np.ndarray, cutoff: float, width: float = 800.0) -> tuple[np.ndarray, np.ndarray]:
    """Split into below / above the cut-off with a smooth crossover."""
    f = max(500.0, cutoff - width / 2)
    low = sosfiltfilt(butter(8, f, btype="low", fs=SR, output="sos"), x)
    return low, x - low


def _similar(a: np.ndarray, b: np.ndarray, cutoff: float) -> float:
    la, _ = _split(a, cutoff)
    lb, _ = _split(b, cutoff)
    if la.std() < 1e-6:
        return 1.0
    return float(np.corrcoef(la, lb)[0, 1])


def restore_dialogue(
    dialogue: DecodedTrack,
    out_path: str,
    *,
    model: str = "audiosr-speech",
    strength: float = 0.5,
    above_cutoff_only: bool = True,
    preview_start: float = 0.0,
    preview_seconds: float | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> dict:
    """Restore a mono dialogue stem. Writes `out_path` and returns a report."""
    if model not in BACKENDS:
        raise ValueError(f"Unknown restoration model {model!r}")
    ensure_backend(model)
    backend = BACKENDS[model]
    with AudioReader(dialogue) as r:
        start = int(preview_start * SR) if preview_seconds else 0
        n = int(preview_seconds * SR) if preview_seconds else r.frames
        x = r.read(start, min(n, r.frames - start))[:, 0]

    cutoff = detect_cutoff(x)
    report: dict = {"model": model, "strength": strength, "cutoff_hz": round(cutoff),
                    "above_cutoff_only": above_cutoff_only, "segments": []}
    y = x.copy()
    if cutoff >= SR / 2 - 1500 and above_cutoff_only:
        report["note"] = "Dialogue already has full bandwidth; nothing to restore."
    else:
        regions = voice_regions(x)
        for i, (a, b) in enumerate(regions):
            seg = x[a:b]
            restored = backend(seg, cutoff)
            if above_cutoff_only:
                low, _ = _split(seg, cutoff)
                _, high_new = _split(restored, cutoff)
                restored = low + high_new
            mixed = (1.0 - strength) * seg + strength * restored
            ok = _similar(seg, mixed, cutoff) > 0.9
            if ok:
                y[a:b] = mixed
            report["segments"].append({"start_s": round((start + a) / SR, 2), "end_s": round((start + b) / SR, 2),
                                       "applied": bool(ok)})
            if on_progress:
                on_progress((i + 1) / max(1, len(regions)) * 100, f"Restoring speech {i + 1} of {len(regions)}")

    # Peak safety: never push the stem into clipping.
    peak = np.abs(y).max() if len(y) else 0.0
    if peak > 0.99:
        y *= 0.99 / peak
    with AudioWriter(out_path, 1) as w:
        w.write(y[:, None])
    write_meta_for(out_path, "1.0", len(y))
    report["preview"] = bool(preview_seconds)
    Path(out_path + ".report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report
