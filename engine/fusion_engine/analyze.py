"""Score each source track: which one has the best sound quality.

The score (0-100) combines the codec class and bitrate with what the audio
actually contains (measured bandwidth, clipping). Measured bandwidth matters
because a high bitrate does not prove a clean source.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np

from .audio.io import SR, AudioReader, DecodedTrack

LOSSLESS = {"TrueHD", "FLAC", "PCM", "DTS-HD MA", "MLP", "ALAC"}


@dataclass
class SourceScore:
    score: float
    codec_points: float
    bandwidth_hz: float
    high_band_db: float  # 12-20 kHz level relative to 1-4 kHz; thin highs mean a damaged source
    clipping_ratio: float
    note: str

    def as_dict(self) -> dict:
        return asdict(self)


DTS_LOSSY = {"DTS", "DTS-ES", "DTS 96/24", "DTS-HD HRA"}


def _codec_points(codec: str, bitrate_kbps: float | None, channels: int) -> tuple[float, str]:
    if codec in LOSSLESS:
        return 60.0, "lossless"
    if codec == "DTS-HD HRA" and not bitrate_kbps:
        return 52.0, "lossy high resolution"
    if not bitrate_kbps:
        return 30.0, "lossy, unknown bitrate"
    per_ch = bitrate_kbps / max(1, channels - (1 if channels >= 6 else 0))
    if codec in DTS_LOSSY:
        # DTS Coherent Acoustics needs more bits than AC-3 for the same quality: about 192 kbps per full
        # channel is very good (1509 kbps 5.1 -> full points, 768 kbps 5.1 -> 0.8).
        pts = float(np.clip(per_ch / 192.0, 0.1, 1.0) * 50.0)
        if codec == "DTS-HD HRA":
            pts = min(55.0, pts * 1.1)
        return pts, f"lossy, {bitrate_kbps:.0f} kbps"
    # About 128 kbps per full channel is very good for AC-3 family codecs.
    pts = float(np.clip(per_ch / 128.0, 0.1, 1.0) * 50.0)
    if codec in ("E-AC-3", "AAC", "Opus", "DTS Express"):
        pts = min(52.0, pts * 1.1)  # more efficient codecs
    return pts, f"lossy, {bitrate_kbps:.0f} kbps"


def measure(reader: AudioReader, probes: int = 24, seconds: float = 4.0) -> tuple[float, float, float]:
    """Return (bandwidth in Hz, high-band level vs 1-4 kHz in dB, share of clipped samples)."""
    n = int(seconds * SR)
    if reader.frames <= n:
        starts = [0]
    else:
        starts = np.linspace(0, reader.frames - n, probes).astype(int).tolist()
    spec = None
    clipped = 0
    total = 0
    for s in starts:
        x = reader.read(s, n)
        clipped += int(np.sum(np.abs(x) >= 0.999))
        total += x.size
        mono = x.mean(axis=1)
        f = np.abs(np.fft.rfft(mono * np.hanning(len(mono)))) ** 2
        spec = f if spec is None else spec + f
    assert spec is not None
    freqs = np.fft.rfftfreq(n, 1 / SR)
    if spec.sum() <= 0:
        return 0.0, -60.0, 0.0
    db = 10 * np.log10(spec / spec.max() + 1e-20)
    mid = float(np.mean(db[(freqs > 1000) & (freqs < 4000)]))
    high = float(np.mean(db[(freqs > 12000) & (freqs < 20000)]))
    # Bandwidth: highest frequency still within 30 dB of the 1-4 kHz level (lossy codecs cut or thin the top).
    smooth = np.convolve(db, np.ones(256) / 256, mode="same")
    above = np.where((smooth > mid - 30) & (freqs > 1000))[0]
    bw = float(freqs[above[-1]]) if len(above) else 0.0
    return bw, high - mid, clipped / max(1, total)


def score_source(track: DecodedTrack, codec: str, bitrate_kbps: float | None, channels: int) -> SourceScore:
    with AudioReader(track) as r:
        bw, hf, clip = measure(r)
    cp, note = _codec_points(codec, bitrate_kbps, channels)
    hf_pts = float(np.clip((hf + 30.0) / 25.0, 0, 1) * 35.0)
    clip_pen = float(min(15.0, clip * 1e5))
    total = round(min(100.0, max(0.0, cp + hf_pts + 5.0 - clip_pen)), 1)
    return SourceScore(total, round(cp, 1), round(bw), round(hf, 1), clip, note)
