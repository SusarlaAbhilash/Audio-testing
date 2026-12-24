"""Audio steps of dubbing: dialogue / music-and-effects split per channel, fitting a voiced line into its
time slot, matching its tone and level to the original line, and placing it in the original channels."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import stft

from ..audio.io import SR, AudioReader, AudioWriter, DecodedTrack, write_meta_for
from ..layouts import LAYOUTS
from ..tools import require_tool

CHUNK_S = 60.0
FADE_S = 1.0


def dialogue_channel_names(layout: str, mode: str) -> list[str]:
    chans = LAYOUTS[layout].channels
    if layout == "1.0":
        return ["C"]
    if layout == "2.0":
        return ["L", "R"]
    if mode == "all_front":
        return [c for c in ("L", "R", "C") if c in chans]
    return ["C"]


def split_dialogue(track: DecodedTrack, separator, channels: list[str], out_dialogue: str, out_me: str,
                   start_s: float = 0.0, end_s: float | None = None,
                   on_progress: Callable[[float], None] | None = None,
                   cancelled: Callable[[], bool] | None = None) -> tuple[DecodedTrack, DecodedTrack]:
    """Write a dialogue track (voice only, in the given channels) and a music-and-effects track
    (everything else, all channels) with dialogue + M&E = original exactly. Outside [start_s, end_s]
    nothing is separated: the original stays in M&E (and is not dubbed)."""
    lay = LAYOUTS[track.layout]
    idx = [lay.index(c) for c in channels]
    n_total = track.frames
    s0 = int(start_s * SR)
    s1 = n_total if end_s is None else min(n_total, int(end_s * SR))
    chunk, fade = int(CHUNK_S * SR), int(FADE_S * SR)
    ramp = np.linspace(0, 1, fade, dtype=np.float32)
    with AudioReader(track) as rd, AudioWriter(out_dialogue, lay.count) as wd, AudioWriter(out_me, lay.count) as wm:
        pos, carry = 0, None  # carry: separated voice of the overlap region from the previous chunk
        block = 10 * SR
        while pos < n_total:
            if cancelled and cancelled():
                raise InterruptedError("Cancelled")
            if pos < s0 or pos >= s1:  # outside the range: copy through
                n = min(block, (s0 - pos) if pos < s0 else n_total - pos)
                x = rd.read(pos, n)
                wd.write(np.zeros_like(x))
                wm.write(x)
                pos += n
                continue
            n = min(chunk, s1 - pos)
            x = rd.read(pos, min(n + fade, s1 - pos))  # read a little more to cross-fade into the next chunk
            voice = np.zeros_like(x)
            for c in idx:
                v, _ = separator.split(x[:, c])
                voice[:, c] = v
            if carry is not None:  # cross-fade from the previous chunk's estimate of this overlap
                k = min(fade, len(voice))
                voice[:k, idx] = carry[:k] * (1 - ramp[:k, None]) + voice[:k, idx] * ramp[:k, None]
            carry = voice[n:, idx].copy() if len(voice) > n else None
            v_out = voice[:n]
            wd.write(v_out)
            wm.write(x[:n] - v_out)
            pos += n
            if on_progress:
                on_progress((pos - s0) / max(1, s1 - s0) * 100)
    return (write_meta_for(out_dialogue, track.layout, n_total, track.source_file, track.stream_index),
            write_meta_for(out_me, track.layout, n_total, track.source_file, track.stream_index))


def mono_mix(x: np.ndarray, idx: list[int]) -> np.ndarray:
    return x[:, idx].mean(axis=1) if len(idx) > 1 else x[:, idx[0]]


def active_rms(x: np.ndarray, sr: int = SR) -> float:
    """RMS over the frames that carry speech (ignores the pauses), so a short line is not judged quieter."""
    hop = sr // 50
    if len(x) < hop:
        return float(np.sqrt(np.mean(x ** 2) + 1e-12))
    fr = x[: len(x) // hop * hop].reshape(-1, hop)
    e = np.mean(fr ** 2, axis=1)
    thr = max(e.max() * 10 ** (-40 / 10), 1e-10)
    act = e[e > thr]
    return float(np.sqrt(act.mean())) if len(act) else 0.0


def trim_silence(x: np.ndarray, thresh_db: float = -45.0, pad_s: float = 0.03) -> np.ndarray:
    hop = SR // 100
    if len(x) < hop * 2:
        return x
    e = np.sqrt(np.mean(x[: len(x) // hop * hop].reshape(-1, hop) ** 2, axis=1))
    ref = e.max() + 1e-12
    on = np.where(20 * np.log10(e / ref + 1e-12) > thresh_db)[0]
    if len(on) == 0:
        return x
    pad = int(pad_s * SR)
    return x[max(0, on[0] * hop - pad): min(len(x), (on[-1] + 1) * hop + pad)]


def stretch(x: np.ndarray, target_len: int) -> np.ndarray:
    """Change the length of a mono clip to target_len samples, keeping the pitch (Rubber Band, else atempo)."""
    if len(x) == 0 or target_len <= 0:
        return np.zeros(max(0, target_len), np.float32)
    ratio = target_len / len(x)
    if abs(ratio - 1) < 0.01:
        y = x
    else:
        with tempfile.TemporaryDirectory(prefix="fusion-fit-") as td:
            src, dst = Path(td) / "a.wav", Path(td) / "b.wav"
            sf.write(src, x.astype(np.float32), SR, subtype="FLOAT")
            tempo = 1.0 / ratio
            ff = require_tool("ffmpeg")
            ok = False
            for af in (f"rubberband=tempo={tempo:.6f}:transients=smooth:formant=preserved",
                       _atempo_chain(tempo)):
                r = subprocess.run([ff, "-v", "error", "-y", "-i", str(src), "-af", af, "-c:a", "pcm_f32le",
                                    str(dst)], capture_output=True)
                if r.returncode == 0:
                    ok = True
                    break
            y = sf.read(dst, dtype="float32")[0] if ok else x
    if len(y) >= target_len:
        return y[:target_len].astype(np.float32)
    return np.pad(y, (0, target_len - len(y))).astype(np.float32)


def _atempo_chain(tempo: float) -> str:
    parts = []
    while tempo > 2.0:
        parts.append("atempo=2.0")
        tempo /= 2.0
    while tempo < 0.5:
        parts.append("atempo=0.5")
        tempo /= 0.5
    parts.append(f"atempo={tempo:.6f}")
    return ",".join(parts)


def plan_length(estimate_s: float, slot_s: float, available_s: float, max_speedup: float,
                max_slowdown: float) -> tuple[float, str]:
    """How long the Telugu line should be. Returns (seconds, note).

    Fill most of the original line's time, never speak faster than max_speedup or slower than max_slowdown
    of the natural pace, and run on into the following silence only as far as allowed."""
    lo, hi = 0.9 * slot_s, max(available_s, 0.3)
    t = min(max(estimate_s, lo), hi)
    t = max(t, estimate_s / max_speedup)
    t = min(t, estimate_s / max_slowdown)
    note = "ok"
    if t > hi + 0.05:
        note = "too_long"
    elif t < 0.75 * slot_s:
        note = "short"
    return t, note


def match_tone(y: np.ndarray, ref: np.ndarray, max_db: float = 6.0) -> np.ndarray:
    """Give the voiced line the original line's broad tone (EQ match in 1/3 octaves, limited to +-max_db),
    so it sits in the same room and microphone sound instead of sounding like a separate studio take."""
    if len(y) < 2048 or len(ref) < 2048:
        return y
    f, _, Y = stft(y, SR, nperseg=2048, noverlap=1536)
    _, _, R = stft(ref, SR, nperseg=2048, noverlap=1536)
    py, pr = np.mean(np.abs(Y) ** 2, axis=1), np.mean(np.abs(R) ** 2, axis=1)
    edges = 62.5 * 2 ** (np.arange(0, 28) / 3)  # 62.5 Hz .. ~16 kHz
    gains = np.ones_like(f)
    centres, gdb = [], []
    for a, b in zip(edges[:-1], edges[1:], strict=False):
        m = (f >= a) & (f < b)
        if m.sum() == 0 or py[m].sum() < 1e-12:
            continue
        g = 10 * np.log10((pr[m].sum() + 1e-12) / (py[m].sum() + 1e-12))
        centres.append(np.sqrt(a * b))
        gdb.append(g)
    if len(gdb) < 4:
        return y
    gdb = np.array(gdb)
    gdb -= np.median(gdb)  # tone only; level is matched separately
    gdb = np.clip(gdb, -max_db, max_db)
    gains = 10 ** (np.interp(np.log(np.maximum(f, 20)), np.log(centres), gdb) / 20)
    from scipy.signal import istft

    _, out = istft(Y * gains[:, None], SR, nperseg=2048, noverlap=1536)
    out = out[: len(y)]
    return np.pad(out, (0, len(y) - len(out))).astype(np.float32)


def channel_levels(dialogue: np.ndarray) -> np.ndarray:
    """Active-speech RMS of the original dialogue in each channel of a line (0 where it has no voice)."""
    return np.array([active_rms(dialogue[:, c]) for c in range(dialogue.shape[1])], dtype=np.float32)


def render_line(voice: np.ndarray, levels: np.ndarray) -> np.ndarray:
    """Place a mono Telugu line into the channels with the original line's level in each channel."""
    r = active_rms(voice)
    unit = voice / r if r > 1e-9 else voice
    return unit[:, None] * levels[None, :]


def mix_lines(me: DecodedTrack, placed: list[tuple[int, np.ndarray]], out_path: str,
              on_progress: Callable[[float], None] | None = None) -> DecodedTrack:
    """Final track = music and effects + every placed Telugu line (start sample, multichannel audio)."""
    lay = LAYOUTS[me.layout]
    placed = sorted(placed, key=lambda p: p[0])
    block = 10 * SR
    j = 0
    active: list[tuple[int, np.ndarray]] = []
    with AudioReader(me) as rd, AudioWriter(out_path, lay.count) as w:
        for pos in range(0, me.frames, block):
            n = min(block, me.frames - pos)
            x = rd.read(pos, n).copy()
            while j < len(placed) and placed[j][0] < pos + n:
                active.append(placed[j])
                j += 1
            keep = []
            for st, a in active:
                a0, a1 = max(st, pos), min(st + len(a), pos + n)
                if a1 > a0:
                    x[a0 - pos:a1 - pos] += a[a0 - st:a1 - st]
                if st + len(a) > pos + n:
                    keep.append((st, a))
            active = keep
            peak = float(np.abs(x).max()) if len(x) else 0.0
            if peak > 0.999:  # a loud line over a loud scene: soft-limit rather than clip
                x = np.tanh(x)
            w.write(x)
            if on_progress:
                on_progress((pos + n) / me.frames * 100)
    return write_meta_for(out_path, me.layout, me.frames, me.source_file, me.stream_index)
