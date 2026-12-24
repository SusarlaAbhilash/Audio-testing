"""Stand-in models for dubbing tests: no downloads, deterministic, fast.

The synthetic film has music/effects outside 250-3600 Hz and two harmonic "voices" (120 Hz and 220 Hz)
inside it, so a band split separates them almost perfectly and voices can be told apart by pitch.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import butter, sosfiltfilt

from fusion_engine.audio.io import SR
from fusion_engine.dub.backends import Segment, SpeakerModel, Word
from fusion_engine.dub.pipeline import Backends

CH = ("L", "R", "C", "LFE", "SL", "SR")
LINES = [  # start, end, speaker f0, channel gains (L, R, C, LFE, SL, SR)
    (2.0, 5.0, 120, (0, 0, 1.0, 0, 0, 0)),
    (7.0, 9.5, 220, (0, 0, 1.0, 0, 0, 0)),
    (12.0, 14.5, 120, (0, 0, 1.0, 0, 0, 0)),
    (17.0, 21.0, 220, (0.5, 0, 0.7, 0, 0, 0)),  # panned between left and centre
    (25.0, 28.0, 120, (0, 0, 0.5, 0, 0.6, 0)),  # partly in the left surround
    (31.0, 33.0, 220, (0, 0.8, 0, 0, 0, 0)),  # off-screen: only in the right channel
]
DUR = 40.0
# background chatter (another voice, never transcribed) in the right surround, overlapping line 5
BACKGROUND = (24.0, 30.0, 170, 5, 0.3)  # start, end, f0, channel, gain


def voice(f0: float, n: int, seed: int = 0) -> np.ndarray:
    t = np.arange(n) / SR
    rng = np.random.default_rng(seed)
    vib = 1 + 0.01 * np.sin(2 * np.pi * 5 * t)
    ph = 2 * np.pi * f0 * np.cumsum(vib) / SR
    x = sum((1 / k) * np.sin(k * ph + rng.uniform(0, 6)) for k in range(1, int(3400 // f0)))
    am = 0.55 + 0.45 * np.sin(2 * np.pi * 4.0 * t) ** 2  # syllables
    return (0.25 * x * am).astype(np.float32)


def band(x: np.ndarray) -> np.ndarray:
    return sosfiltfilt(butter(6, [250, 3600], "bandpass", fs=SR, output="sos"), x).astype(np.float32)


def make_film(folder: Path) -> tuple[Path, np.ndarray, np.ndarray]:
    """A 40 s 5.1 film in an MKV. Returns (file, music-and-effects, dialogue) as (n, 6) arrays."""
    n = int(DUR * SR)
    rng = np.random.default_rng(1)
    t = np.arange(n) / SR
    low = sosfiltfilt(butter(4, 150, "lowpass", fs=SR, output="sos"), rng.standard_normal(n)).astype(np.float32)
    me = np.zeros((n, 6), np.float32)
    for c, g in ((0, 0.3), (1, 0.3), (4, 0.2), (5, 0.2), (2, 0.15)):
        me[:, c] = g * np.roll(low, c * 1000) + 0.02 * np.sin(2 * np.pi * (6000 + 300 * c) * t)
    me[:, 3] = 0.3 * np.sin(2 * np.pi * 40 * t)
    dlg = np.zeros((n, 6), np.float32)
    for i, (a, b, f0, g) in enumerate(LINES):
        s0, s1 = int(a * SR), int(b * SR)
        v = band(voice(f0, s1 - s0, i))
        fade = int(0.02 * SR)
        v[:fade] *= np.linspace(0, 1, fade)
        v[-fade:] *= np.linspace(1, 0, fade)
        for c, gc in enumerate(g):
            dlg[s0:s1, c] += gc * v
    a, b, f0, c, g = BACKGROUND
    s0, s1 = int(a * SR), int(b * SR)
    me[s0:s1, c] += g * band(voice(f0, s1 - s0, 99))  # part of the film's sound: must stay
    wav = folder / "film.wav"
    sf.write(wav, me + dlg, SR, subtype="FLOAT")
    mkv = folder / "film.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=64x36:r=24:d=40",
                    "-i", str(wav), "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-c:a", "flac",
                    "-channel_layout", "5.1(side)", "-metadata:s:a:0", "language=eng", "-shortest", str(mkv)],
                   check=True)
    return mkv, me, dlg


class FakeSeparator:
    def split(self, x):
        v = band(x)
        return v, x - v

    def close(self):
        pass


class FakeASR:
    def detect_language(self, x16):
        return "en"

    def transcribe(self, x16, language):
        segs = []
        for i, (a, b, _, _) in enumerate(LINES, 1):
            if b * 16000 > len(x16) + 16000 * 1000:  # never: kept simple
                continue
            m = (a + b) / 2
            segs.append(Segment(a, b, f"line {i}", [Word(a, m, " line"), Word(m, b, f" {i}.")]))
        return segs


class RangeASR(FakeASR):
    """Real recognisers see only the decoded range, with times from its start."""

    def __init__(self, start: float, end: float):
        self.a, self.b = start, end

    def transcribe(self, x16, language):
        out = []
        for i, (a, b, _, _) in enumerate(LINES, 1):
            if a >= self.a and b <= self.b:
                m = (a + b) / 2 - self.a
                out.append(Segment(a - self.a, b - self.a, f"line {i}",
                                   [Word(a - self.a, m, " line"), Word(m, b - self.a, f" {i}.")]))
        return out


class FakeTranslator:
    def candidates(self, texts, n=4, context=None):
        # short, medium and long Telugu candidates: the chooser should pick by fit
        return [["ఒక మాట.", "ఇది ఒక చిన్న వాక్యం.", "ఇది చాలా చాలా పొడవైన తెలుగు వాక్యం, సమయానికి సరిపోదు."]
                for _ in texts]


class FakeVoice:
    """Speaks a harmonic tone at the reference's pitch, for exactly `seconds`."""

    calls: list = []

    def speak(self, text, ref, ref_text, seconds=None):
        FakeVoice.calls.append(text)
        f0 = estimate_f0(ref)
        n = int((seconds or 2.0) * SR)
        return band(voice(f0, n, len(FakeVoice.calls)))


def estimate_f0(x):
    seg = x[: SR * 2]
    ac = np.correlate(seg, seg, "full")[len(seg) - 1:]
    lo, hi = SR // 400, SR // 80
    return SR / (lo + int(np.argmax(ac[lo:hi])))


class FakeBackends(Backends):
    def __init__(self, asr=None):
        self.asr = asr or FakeASR()

    def check(self, spec):
        pass

    def separator(self, model):
        return FakeSeparator()

    def transcriber(self, model):
        return self.asr

    def speaker_model(self):
        return SpeakerModel(prefer_neural=False)

    def translator(self, source, quality):
        return FakeTranslator()

    def voice(self):
        return FakeVoice()
