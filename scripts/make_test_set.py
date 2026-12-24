"""Build a synthetic multi-language test film with known ground truth.

One shared 7.1 music-and-effects bed, three different "dialogue" stems, and
three versions that differ the way real releases do:
  tamil    7.1, lossless FLAC, reference timing            (best quality + placement)
  hindi    5.1, E-AC-3 192 kbps, starts 250 ms late,       (target dialogue, low bitrate)
           with 2.5 s cut out about halfway
  english  5.1, AC-3 448 kbps, PAL speed-up (4.1% faster)  (extra donor)
  german   5.1, AC-3 448 kbps, PAL speed-up WITHOUT pitch change (pitch-corrected release)
Each version is an MKV with a small video track, like a real film file.

Usage: python scripts/make_test_set.py OUT_DIR [--seconds 75]
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr

SR = 48000
CH71 = ["L", "R", "C", "LFE", "BL", "BR", "SL", "SR"]


def music(n: int, rng: np.random.Generator) -> np.ndarray:
    t = np.arange(n) / SR
    out = np.zeros(n)
    chords = [(220, 277, 330), (196, 247, 294), (175, 220, 262), (165, 208, 247)]
    for i, chord in enumerate(chords * (int(n / SR / 8) + 1)):
        s, e = int(i * 2 * SR), int((i + 1) * 2 * SR)
        if s >= n:
            break
        e = min(e, n)
        seg_t = t[s:e]
        env = np.minimum(1, (seg_t - seg_t[0]) * 8) * np.exp(-(seg_t - seg_t[0]) * 0.6)
        for f in chord:
            for h in range(1, 6):
                out[s:e] += env * np.sin(2 * np.pi * f * h * seg_t + rng.uniform(0, 6)) / (h * 1.6)
    return 0.08 * out


def effects(n: int, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """A few broadband hits that move around the room. Returns (signal, pan position 0..1 over time)."""
    sig = np.zeros(n)
    pan = np.zeros(n)
    for _ in range(int(n / SR / 3)):
        s = int(rng.uniform(0, n - SR))
        L = int(rng.uniform(0.2, 0.8) * SR)
        burst = rng.standard_normal(L) * np.exp(-np.linspace(0, 6, L))
        sig[s : s + L] += 0.25 * burst
        pan[s : s + L] = np.linspace(rng.uniform(0, 1), rng.uniform(0, 1), L)
    return sig, pan


def dialogue(n: int, seed: int) -> np.ndarray:
    """Speech-like signal: voiced harmonics with a moving pitch, in syllables and phrases."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / SR
    f0 = 140 + 40 * np.sin(2 * np.pi * 0.7 * t + seed) + 15 * np.sin(2 * np.pi * 3.1 * t)
    phase = 2 * np.pi * np.cumsum(f0) / SR
    voiced = sum(np.sin(h * phase) / h for h in range(1, 25))
    syl = np.clip(np.sin(2 * np.pi * (4.0 + seed * 0.3) * t + rng.uniform(0, 6)), 0, None) ** 2
    phrases = np.zeros(n)
    pos = 0
    while pos < n:
        talk = int(rng.uniform(1.5, 4.0) * SR)
        phrases[pos : pos + talk] = 1
        pos += talk + int(rng.uniform(0.8, 2.5) * SR)
    fric = rng.standard_normal(n) * 0.15
    return (0.12 * voiced * syl + fric * syl * 0.3) * phrases


def bed_71(n: int, rng: np.random.Generator) -> np.ndarray:
    m = music(n, rng)
    fx, pan = effects(n, rng)
    amb = rng.standard_normal((n, 8)) * 0.004
    bed = np.zeros((n, 8))
    bed[:, 0] += m * 0.8
    bed[:, 1] += m * 0.8
    bed[:, 2] += m * 0.3
    bed[:, 6] += m * 0.35
    bed[:, 7] += m * 0.35
    bed[:, 4] += m * 0.25
    bed[:, 5] += m * 0.25
    # Effects pan around: front L -> side -> back R as pan goes 0 -> 1.
    ring = [0, 6, 4, 5, 7, 1]
    pos = pan * (len(ring) - 1)
    for i, ch in enumerate(ring):
        gain = np.clip(1 - np.abs(pos - i), 0, 1)
        bed[:, ch] += fx * gain
    lfe = np.convolve(fx + m, np.ones(400) / 400, mode="same")
    bed[:, 3] += lfe * 0.6
    return bed + amb


def to_51(x71: np.ndarray) -> np.ndarray:
    L, R, C, LFE, BL, BR, SL, SR_ = (x71[:, i] for i in range(8))
    return np.stack([L, R, C, LFE, (SL + BL) * 0.7071, (SR_ + BR) * 0.7071], axis=1)


def encode(wav: Path, out: Path, codec: list[str], layout: str, video: bool = True) -> None:
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if video:
        dur = sf.info(str(wav)).duration
        args += ["-f", "lavfi", "-i", f"color=c=black:s=320x180:r=24000/1001:d={dur:.3f}"]
    args += ["-i", str(wav)]
    if video:
        args += ["-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-q:v", "10"]
    args += ["-af", f"channelmap=channel_layout={layout}", *codec, str(out)]
    subprocess.run(args, check=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--seconds", type=float, default=75.0)
    a = ap.parse_args()
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(7)
    n = int(a.seconds * SR)

    bed = bed_71(n, rng)
    dia = {"tam": dialogue(n, 1), "hin": dialogue(n, 2), "eng": dialogue(n, 3)}
    sf.write(out / "truth_me_71.wav", bed.astype(np.float32), SR, subtype="FLOAT")
    sf.write(out / "truth_dialogue_hin.wav", dia["hin"].astype(np.float32), SR, subtype="FLOAT")

    # Tamil: 7.1 lossless, reference timing.
    tam = bed.copy()
    tam[:, 2] += dia["tam"]
    sf.write(out / "_tam.wav", tam.astype(np.float32), SR, subtype="FLOAT")
    encode(out / "_tam.wav", out / "movie_tamil.mkv", ["-c:a", "flac", "-metadata:s:a:0", "language=tam"], "7.1")

    # Hindi: 5.1, starts 250 ms late, 2.5 s cut out at 40 s, low bitrate E-AC-3.
    hin = to_51(bed)
    hin[:, 2] += dia["hin"]
    cut_at = round(a.seconds * 0.53, 2)
    cut0, cut1 = int(cut_at * SR), int((cut_at + 2.5) * SR)
    hin = np.concatenate([np.zeros((int(0.25 * SR), 6)), hin[:cut0], hin[cut1:]])
    sf.write(out / "_hin.wav", hin.astype(np.float32), SR, subtype="FLOAT")
    encode(out / "_hin.wav", out / "movie_hindi.mkv",
           ["-c:a", "eac3", "-b:a", "192k", "-metadata:s:a:0", "language=hin"], "5.1(side)")

    # Hindi, panned: the same, but from 4 s to 12 s the dialogue is also in the left channel
    # (C 0.8, L 0.6), as when a speaker stands to the left of the screen.
    hp = to_51(bed)
    p0, p1 = int(4 * SR), int(12 * SR)
    ramp = np.ones(p1 - p0)
    ramp[:2400], ramp[-2400:] = np.linspace(0, 1, 2400), np.linspace(1, 0, 2400)
    c_gain = np.ones(n)
    c_gain[p0:p1] = 1 - 0.2 * ramp
    hp[:, 2] += dia["hin"] * c_gain
    hp[p0:p1, 0] += dia["hin"][p0:p1] * 0.6 * ramp
    hp = np.concatenate([np.zeros((int(0.25 * SR), 6)), hp[:cut0], hp[cut1:]])
    sf.write(out / "_hinp.wav", hp.astype(np.float32), SR, subtype="FLOAT")
    encode(out / "_hinp.wav", out / "movie_hindi_panned.mkv",
           ["-c:a", "eac3", "-b:a", "192k", "-metadata:s:a:0", "language=hin"], "5.1(side)")

    # Hindi as Dolby TrueHD 5.1 (lossless; FFmpeg's experimental encoder, bit-exact): a Dolby lossless source.
    encode(out / "_hin.wav", out / "movie_hindi_truehd.mkv",
           ["-c:a", "truehd", "-strict", "-2", "-metadata:s:a:0", "language=hin"], "5.1(side)")

    # Tamil as DTS 5.1 (core, 1509 kbps): a DTS source, same timing as the Tamil track. FFmpeg's DTS encoder
    # is experimental (-strict -2); it is only used here to make a test input.
    sf.write(out / "_tamdts.wav", to_51(tam).astype(np.float32), SR, subtype="FLOAT")
    encode(out / "_tamdts.wav", out / "movie_tamil_dts.mkv",
           ["-c:a", "dca", "-strict", "-2", "-b:a", "1509k", "-metadata:s:a:0", "language=tam"], "5.1(side)")

    # English: 5.1, PAL speed-up (plays 4.1% faster, pitch up), AC-3 448 kbps.
    eng = to_51(bed)
    eng[:, 2] += dia["eng"]
    ratio = (24000 / 1001) / 25.0
    eng = soxr.resample(eng, SR, SR * ratio, quality="VHQ")
    sf.write(out / "_eng.wav", eng.astype(np.float32), SR, subtype="FLOAT")
    encode(out / "_eng.wav", out / "movie_english.mkv",
           ["-c:a", "ac3", "-b:a", "448k", "-metadata:s:a:0", "language=eng"], "5.1(side)")

    # German: 5.1, sped up 4.1% with the pitch kept (time-stretched), AC-3 448 kbps.
    ger = to_51(bed)
    ger[:, 2] += dialogue(n, 4)
    sf.write(out / "_ger_src.wav", ger.astype(np.float32), SR, subtype="FLOAT")
    tempo = f"{25.0 / (24000 / 1001):.9f}"
    for af in (f"rubberband=tempo={tempo}", f"atempo={tempo}"):  # some FFmpeg builds lack rubberband
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(out / "_ger_src.wav"),
                            "-af", af, "-c:a", "pcm_f32le", str(out / "_ger.wav")])
        if r.returncode == 0:
            break
    else:
        raise SystemExit("FFmpeg could not time-stretch the German test track")
    encode(out / "_ger.wav", out / "movie_german.mkv",
           ["-c:a", "ac3", "-b:a", "448k", "-metadata:s:a:0", "language=ger"], "5.1(side)")

    for f in out.glob("_*.wav"):
        f.unlink()
    truth = {
        "hindi": {"delay_s": 0.25, "cut_at_s": cut_at, "cut_len_s": 2.5},
        "english": {"speed_ratio_to_undo": 25.0 / (24000 / 1001), "pitch": "raised"},
        "german": {"speed_ratio_to_undo": 25.0 / (24000 / 1001), "pitch": "kept"},
        "seconds": a.seconds,
    }
    (out / "truth.json").write_text(json.dumps(truth, indent=2))
    print(f"Test set written to {out}")


if __name__ == "__main__":
    main()
