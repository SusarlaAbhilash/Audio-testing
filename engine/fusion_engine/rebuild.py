"""Best-source rebuild and reference-guided upmix.

For every block of the target timeline:
  1. Read every available source, aligned with its edit map (sub-sample).
  2. Dialogue: in the target's own layout, estimate the music-and-effects (M&E)
     that all versions share, and keep what is left in the target's centre:
     that is the target dialogue.
  3. Sound quality: estimate the M&E in the best-quality source's layout, so
     its foreign dialogue is removed and its clean sound is kept.
  4. Placement: if another source already has the output layout, use its
     channel energy shares as a map for the quality source (reference-guided
     upmix). Otherwise use a generic up/downmix.
  5. Write the M&E bed (output layout) and the dialogue stem (mono) separately.

All estimates are soft time-frequency masks on real source audio; nothing is
generated. With one source per channel the audio is passed through unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
from scipy.ndimage import uniform_filter
from scipy.signal import istft, stft

from .audio.io import SR, AudioReader, AudioWriter, DecodedTrack, write_meta_for
from .layouts import LAYOUTS, Layout
from .sync import EditMap

NFFT = 2048
HOP = 512
EPS = 1e-9


@dataclass
class Source:
    name: str
    track: DecodedTrack  # aligned file (speed-corrected if needed)
    edit_map: EditMap | None  # None for the target itself
    score: float
    is_target: bool = False
    # False for time-stretched sources: their level is usable, their waveform phase is not.
    phase_ok: bool = True


@dataclass
class BlockRecord:
    start_s: float
    end_s: float
    quality_source: str
    placement_source: str | None
    method: str  # "rebuild" | "fallback"
    sources: list[str]
    channels: dict[str, list[str]] = field(default_factory=dict)  # output channel -> sources used
    separated: bool = False  # neural separation was used for the centre in this block
    side_dialogue: bool = False  # target dialogue was found outside the centre and kept there


# ---------------------------------------------------------------- channel maths

def fold_matrix(src: Layout, dst: Layout) -> np.ndarray | None:
    """Downmix matrix (dst x src) when dst has no more channels than src; None if not possible."""
    if src.name == dst.name:
        return np.eye(src.count, dtype=np.float32)
    if dst.count > src.count:
        return None
    M = np.zeros((dst.count, src.count), np.float32)
    s = {c: i for i, c in enumerate(src.channels)}

    def add(d: str, c: str, g: float) -> None:
        if c in s and dst.has(d):
            M[dst.index(d), s[c]] += g

    if dst.name in ("5.1", "7.1"):
        for c in ("L", "R", "C", "LFE"):
            add(c, c, 1.0)
        if dst.name == "7.1":
            for c in ("BL", "BR", "SL", "SR"):
                add(c, c, 1.0)
        else:
            for d, cs in (("SL", ("SL", "BL")), ("SR", ("SR", "BR"))):
                present = [c for c in cs if c in s]
                for c in present:
                    add(d, c, 0.7071 if len(present) > 1 else 1.0)
        for c, d in (("TFL", "L"), ("TFR", "R"), ("TBL", "SL"), ("TBR", "SR")):
            add(d, c, 0.7071)
    elif dst.name == "2.0":
        for c in src.channels:
            if c in ("L", "TFL"):
                add("L", c, 1.0 if c == "L" else 0.5)
            elif c in ("R", "TFR"):
                add("R", c, 1.0 if c == "R" else 0.5)
            elif c == "C":
                add("L", c, 0.7071)
                add("R", c, 0.7071)
            elif c in ("SL", "BL", "TBL"):
                add("L", c, 0.7071 if src.count <= 6 else 0.5)
            elif c in ("SR", "BR", "TBR"):
                add("R", c, 0.7071 if src.count <= 6 else 0.5)
    elif dst.name == "1.0":
        M[0, :] = 1.0 / src.count
    else:
        return None
    return M


def direct_channel_ok(src: Layout, dst: Layout, ch: str) -> bool:
    """Can a source with fewer channels supply this channel of a larger layout directly?"""
    if not src.has(ch):
        return False
    if ch in ("L", "R", "C", "LFE"):
        return src.count >= 6 and dst.count >= 6
    if src.name == "7.1" and dst.name == "7.1.4":
        return True
    return False


def candidate(x: np.ndarray, src: Layout, dst: Layout, ch: str) -> np.ndarray | None:
    """Signal of `src` that corresponds to channel `ch` of `dst` (time-domain block), or None."""
    M = fold_matrix(src, dst)
    if M is not None:
        return x @ M[dst.index(ch)]
    if direct_channel_ok(src, dst, ch):
        return x[:, src.index(ch)]
    return None


# ---------------------------------------------------------------- STFT helpers

def _stft(x: np.ndarray) -> np.ndarray:
    _, _, Z = stft(x, fs=SR, window="hann", nperseg=NFFT, noverlap=NFFT - HOP, axis=0)
    return Z.astype(np.complex64)  # shape (freq, frames)


def _istft(Z: np.ndarray, n: int) -> np.ndarray:
    _, x = istft(Z, fs=SR, window="hann", nperseg=NFFT, noverlap=NFFT - HOP)
    x = x[:n]
    if len(x) < n:
        x = np.pad(x, (0, n - len(x)))
    return x.astype(np.float32)


def _frac_shift(Z: np.ndarray, frac: float) -> np.ndarray:
    """Advance a signal by `frac` samples (0 <= frac < 1) in the STFT domain."""
    if abs(frac) < 1e-6:
        return Z
    k = np.arange(Z.shape[0])[:, None]
    return Z * np.exp(1j * 2 * np.pi * k * frac / NFFT).astype(np.complex64)


def _smooth(m: np.ndarray) -> np.ndarray:
    return uniform_filter(m, size=(3, 5), mode="nearest")


AGREE_THR = 0.35  # relative complex difference under which two versions count as "the same sound"


def shared_estimate(base: np.ndarray, others: list[np.ndarray], *, complex_out: bool = False):
    """Magnitude of the sound all versions share, per time-frequency bin.

    Music and effects are the same recording in every version, so where two
    versions agree in both level and phase, that bin holds no dialogue in
    either: their average is the shared sound. Where no pair agrees, every
    version has its own dialogue there, and the smallest magnitude is the
    safest estimate.
    """
    cands = [base, *others]
    mags = np.stack([np.abs(c) for c in cands])
    if len(cands) == 1:
        return (base, np.zeros(base.shape, np.float32)) if complex_out else mags[0]
    best_r = np.full(base.shape, np.inf, np.float32)
    best_m = np.zeros(base.shape, np.float32)
    best_c = np.zeros(base.shape, np.complex64)
    for i in range(len(cands)):
        for j in range(i + 1, len(cands)):
            r = np.abs(cands[i] - cands[j]) / (mags[i] + mags[j] + EPS)
            better = r < best_r
            best_r = np.where(better, r, best_r)
            best_m = np.where(better, 0.5 * (mags[i] + mags[j]), best_m)
            if complex_out:
                best_c = np.where(better, 0.5 * (cands[i] + cands[j]), best_c)
    agree = np.clip(1.0 - best_r / AGREE_THR, 0.0, 1.0)
    floor = mags.min(axis=0)
    est = agree * best_m + (1.0 - agree) * floor
    if complex_out:
        return best_c, agree.astype(np.float32), est
    return est


def shared_mask(base: np.ndarray, others: list[np.ndarray]) -> np.ndarray:
    """Mask keeping the part of `base` that the other versions share."""
    if not others:
        return np.ones(base.shape, np.float32)
    est = shared_estimate(base, others)
    m = np.clip(est / (np.abs(base) + EPS), 0.0, 1.0)
    return uniform_filter(m, size=(1, 3), mode="nearest").astype(np.float32)


def _decorrelate(Z: np.ndarray, delay_ms: float) -> np.ndarray:
    k = np.arange(Z.shape[0])[:, None]
    d = delay_ms * SR / 1000.0
    return Z * np.exp(-1j * 2 * np.pi * k * d / NFFT).astype(np.complex64)


def _lowpass(Z: np.ndarray, hz: float = 120.0) -> np.ndarray:
    out = Z.copy()
    cutoff = int(hz / (SR / NFFT))
    out[cutoff + 1 :] = 0
    return out


def _side_gain(mag_d: np.ndarray, mag_c: np.ndarray, strong: np.ndarray) -> np.ndarray:
    """Per STFT frame: the level at which the centre voice appears in another channel, over a sliding ~1 s
    window, or 0 where that channel's leftover does not follow the centre voice (not a panned voice)."""
    frames = mag_c.shape[1]
    out = np.zeros(frames, np.float32)
    la, lb = np.log(mag_d + 1e-7), np.log(mag_c + 1e-7)
    half = SIDE_WIN // 2
    step = 8
    centres, gains = [], []
    for t in range(0, frames, step):
        a, b = max(0, t - half), min(frames, t + half)
        m = strong[:, a:b]
        if m.sum() < 40:
            centres.append(t)
            gains.append(0.0)
            continue
        # compare how each frequency changes over time (syllables), not the spectral tilt both share
        wa, wb = la[:, a:b], lb[:, a:b]
        x = (wa - wa.mean(axis=1, keepdims=True))[m]
        y = (wb - wb.mean(axis=1, keepdims=True))[m]
        r = float(np.corrcoef(x, y)[0, 1]) if x.std() > 0 and y.std() > 0 else 0.0
        g = float(np.sqrt(np.sum(mag_d[:, a:b][m] ** 2) / (np.sum(mag_c[:, a:b][m] ** 2) + EPS)))
        ok = r >= SIDE_CORR and 20 * np.log10(g + 1e-6) >= SIDE_DIALOGUE_DB
        centres.append(t)
        gains.append(min(g, 2.0) if ok else 0.0)
    gains_a = np.array(gains)
    # a panned voice lasts: drop passes shorter than ~0.5 s (stray matches in music or noise)
    on = gains_a > 0
    i = 0
    while i < len(on):
        if on[i]:
            j = i
            while j < len(on) and on[j]:
                j += 1
            if (j - i) * step < SIDE_MIN_FRAMES:
                gains_a[i:j] = 0.0
            i = j
        else:
            i += 1
    out[:] = np.interp(np.arange(frames), centres, gains_a)
    return out


def map_channel(ch: str, dst: Layout) -> list[tuple[str, float]]:
    """Where a channel of one layout goes in another: the same channel if it exists, else its nearest."""
    if dst.has(ch):
        return [(ch, 1.0)]
    near = {"BL": ["SL", "L"], "BR": ["SR", "R"], "SL": ["BL", "L"], "SR": ["BR", "R"],
            "TFL": ["L"], "TFR": ["R"], "TBL": ["BL", "SL", "L"], "TBR": ["BR", "SR", "R"], "C": []}
    for alt in near.get(ch, []):
        if dst.has(alt):
            return [(alt, 0.7071 if alt in ("L", "R") and ch not in ("L", "R") else 1.0)]
    if ch == "C" and dst.has("L"):
        return [("L", 0.7071), ("R", 0.7071)]
    return []


def generic_convert(bed: dict[str, np.ndarray], src: Layout, dst: Layout) -> dict[str, np.ndarray]:
    """Generic up/downmix of an M&E bed in the STFT domain (used when no placement reference exists)."""
    M = fold_matrix(src, dst)
    shape = next(iter(bed.values())).shape
    zero = np.zeros(shape, np.complex64)
    if M is not None:
        out = {}
        for i, d in enumerate(dst.channels):
            acc = zero.copy()
            for j, c in enumerate(src.channels):
                if M[i, j]:
                    acc += M[i, j] * bed[c]
            out[d] = acc
        return out
    out = {c: bed.get(c, zero) for c in dst.channels}
    if src.name == "2.0":
        out["C"] = zero.copy()
        out["LFE"] = _lowpass(bed["L"] + bed["R"]) * 0.5
        out["SL"] = _decorrelate(bed["L"], 12.0) * 0.5
        out["SR"] = _decorrelate(bed["R"], 15.0) * 0.5
        src = LAYOUTS["5.1"]
    if src.name == "5.1" and dst.count >= 8:
        sl, sr = out["SL"], out["SR"]
        out["SL"], out["SR"] = sl * 0.7071, sr * 0.7071
        out["BL"] = _decorrelate(sl, 9.0) * 0.7071
        out["BR"] = _decorrelate(sr, 11.0) * 0.7071
    if dst.name == "7.1.4":
        out["TFL"] = _decorrelate(out["L"] + out["SL"], 7.0) * 0.25
        out["TFR"] = _decorrelate(out["R"] + out["SR"], 8.0) * 0.25
        out["TBL"] = _decorrelate(out["BL"], 10.0) * 0.3
        out["TBR"] = _decorrelate(out["BR"], 13.0) * 0.3
    return out


def reference_guided(q_bed: dict[str, np.ndarray], q_layout: Layout,
                     p_bed: dict[str, np.ndarray], dst: Layout) -> dict[str, np.ndarray]:
    """Place the quality source's sound using the placement reference's channel energy shares."""
    chans = [c for c in dst.channels if c != "LFE"]
    p_pow = np.stack([np.abs(p_bed[c]) ** 2 for c in chans])
    p_pow = uniform_filter(p_pow, size=(1, 3, 5), mode="nearest")
    G = p_pow / (p_pow.sum(axis=0, keepdims=True) + EPS)
    q_chans = [c for c in q_layout.channels if c != "LFE"]
    E = sum(np.abs(q_bed[c]) ** 2 for c in q_chans)
    out: dict[str, np.ndarray] = {}
    for i, c in enumerate(chans):
        mag = np.sqrt(G[i] * E)
        if q_layout.has(c) and (q_layout.count == dst.count or c in ("L", "R", "C")):
            ref = q_bed[c]
        else:
            ref = p_bed[c]
        phase = ref / (np.abs(ref) + EPS)
        out[c] = (mag * phase).astype(np.complex64)
    if dst.has("LFE"):
        out["LFE"] = q_bed["LFE"] if q_layout.has("LFE") else _lowpass(sum(q_bed[c] for c in q_chans)) * 0.3
    return out


# ---------------------------------------------------------------- calibration

def calibrate_gains(target: Source, sources: list[Source], domain: Layout, base: Source,
                    probes: int = 12, seconds: float = 4.0
                    ) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    """Per-source, per-channel gains g so that base[ch] ~ g * candidate[ch] (least squares),
    and the correlation of each channel with the base (near 1: the channel is the same sound)."""
    n = int(seconds * SR)
    gains: dict[str, dict[str, float]] = {}
    corrs: dict[str, dict[str, float]] = {}
    starts = np.linspace(0, max(0, target.track.frames - n), probes).astype(int)
    readers = {s.name: AudioReader(s.track) for s in sources}
    try:
        for s in sources:
            if s is base:
                continue
            num: dict[str, float] = {}
            den: dict[str, float] = {}
            bb: dict[str, float] = {}
            for p in starts:
                xb = _read_aligned(readers[base.name], base, int(p), n)
                xs = _read_aligned(readers[s.name], s, int(p), n)
                if xb is None or xs is None:
                    continue
                for ch in domain.channels:
                    b = candidate(xb, LAYOUTS[base.track.layout], domain, ch)
                    c = candidate(xs, LAYOUTS[s.track.layout], domain, ch)
                    if b is None or c is None:
                        continue
                    num[ch] = num.get(ch, 0.0) + float(np.dot(b, c))
                    den[ch] = den.get(ch, 0.0) + float(np.dot(c, c))
                    bb[ch] = bb.get(ch, 0.0) + float(np.dot(b, b))
            g = {ch: num[ch] / den[ch] for ch in num if den[ch] > 1e-6}
            corrs[s.name] = {ch: num[ch] / np.sqrt(den[ch] * bb[ch] + 1e-12) for ch in num}
            # Centre carries different dialogue: use the other channels' gain for it.
            others = [v for k, v in g.items() if k not in ("C", "LFE") and v > 0]
            if others:
                g["C"] = float(np.median(others))
            gains[s.name] = {k: float(np.clip(v, 0.05, 20.0)) for k, v in g.items()}
    finally:
        for r in readers.values():
            r.close()
    return gains, corrs


SHARED_CORR = 0.9  # channels this similar across versions carry no differing dialogue: copy, don't mask
SIDE_DIALOGUE_DB = -14.0  # a panned voice outside the centre is kept only above this level re the centre voice
SIDE_MIN_FRAMES = 47  # ... lasting at least ~0.5 s
SIDE_CORR = 0.6  # ... and only where its leftover follows the centre voice over time (correlation of log spectra
                 # with each frequency's mean removed; on the test film a panned voice reached 0.8, other
                 # windows stayed at or below 0.32)
SIDE_WIN = 94  # frames (~1 s) over which match and level are judged
SEP_NEED = 0.25  # share of centre energy where no two versions agree, above which neural separation runs


def _disagreement(X: np.ndarray, agree: np.ndarray) -> float:
    """Energy-weighted share of a signal where no two versions agree (0 = all agree)."""
    w = np.abs(X) ** 2
    return float(((1.0 - agree) * w).sum() / (w.sum() + EPS))


def _read_aligned(reader: AudioReader, src: Source, start: int, n: int, *, frac_out: list | None = None
                  ) -> np.ndarray | None:
    """Read `n` samples of a source aligned to target samples [start, start+n). None if unavailable."""
    if src.edit_map is None:
        if frac_out is not None:
            frac_out.append(0.0)
        return reader.read(start, n)
    at = src.edit_map.offset_at(start + n // 2)
    if at is None:
        return None
    off = at[0]
    i0 = int(np.floor(off))
    if frac_out is not None:
        frac_out.append(off - i0)
    return reader.read(start + i0, n)


# ---------------------------------------------------------------- main

def _block_bounds(total: int, block: int, cuts: list[int]) -> list[tuple[int, int]]:
    edges = set(range(0, total, block)) | {c for c in cuts if 0 < c < total} | {total}
    e = sorted(edges)
    out = []
    for a, b in zip(e[:-1], e[1:], strict=False):
        if b - a < SR // 4 and out:  # merge slivers into the previous block
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def rebuild(
    target: Source,
    donors: list[Source],
    out_layout: Layout,
    work_dir: str,
    *,
    upmix_mode: str = "reference_guided",
    block_seconds: float = 10.0,
    margin_seconds: float = 0.5,
    on_progress: Callable[[float, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    separator=None,
    prefer_quality: str | None = None,
) -> dict:
    """Run the rebuild. Writes bed.wav (output layout) and dialogue.wav (mono). Returns a report.

    `separator` (optional, see separate/): neural voice/rest separation used for the centre
    channel only in blocks where the language versions disagree.
    """
    wd = Path(work_dir)
    all_src = [target, *donors]
    t_layout = LAYOUTS[target.track.layout]
    quality = next((s for s in all_src if prefer_quality and s.name == prefer_quality), None) or \
        max(all_src, key=lambda s: s.score)
    q_layout = LAYOUTS[quality.track.layout]
    placement = None
    if q_layout.name != out_layout.name and upmix_mode == "reference_guided":
        exact = [s for s in all_src if s.track.layout == out_layout.name]
        if exact:
            placement = max(exact, key=lambda s: s.score)

    gains_t, _ = calibrate_gains(target, all_src, t_layout, target)  # sources -> target scale
    gains_q, corrs_q = calibrate_gains(target, all_src, q_layout, quality)  # sources -> quality scale
    gains_p, corrs_p = (calibrate_gains(target, all_src, LAYOUTS[placement.track.layout], placement)
                        if placement else ({}, {}))
    # Quality source scale relative to the target, for converting the dialogue.
    q_to_t_c = gains_t.get(quality.name, {}).get("C", 1.0) if quality is not target else 1.0

    cuts = []
    for d in donors:
        if d.edit_map:
            for s in d.edit_map.segments:
                cuts += [s.target_start, s.target_end]
    total = target.track.frames
    blocks = _block_bounds(total, int(block_seconds * SR), cuts)
    margin = int(margin_seconds * SR)

    readers = {s.name: AudioReader(s.track) for s in all_src}
    bed_path, dia_path = str(wd / "bed.wav"), str(wd / "dialogue.wav")
    sides_path = str(wd / "dialogue_sides.wav")
    side_seconds = 0.0
    records: list[BlockRecord] = []
    try:
        with AudioWriter(bed_path, out_layout.count) as bed_w, AudioWriter(dia_path, 1) as dia_w, \
                AudioWriter(sides_path, out_layout.count) as side_w:
            for bi, (b0, b1) in enumerate(blocks):
                if cancelled and cancelled():
                    raise InterruptedError("Cancelled")
                n = (b1 - b0) + 2 * margin
                start = b0 - margin
                # Read every available source, aligned.
                data: dict[str, np.ndarray] = {}
                fracs: dict[str, float] = {}
                for s in all_src:
                    fr: list[float] = []
                    x = _read_aligned(readers[s.name], s, start, n, frac_out=fr)
                    if x is not None and s.edit_map is not None:
                        # Only use a donor if the block sits inside one segment.
                        a0, a1 = s.edit_map.offset_at(b0), s.edit_map.offset_at(b1 - 1)
                        if a0 is None or a1 is None or abs(a0[0] - a1[0]) > 1:
                            x = None
                    if x is not None:
                        data[s.name] = x
                        fracs[s.name] = fr[0] if fr else 0.0
                avail = [s for s in all_src if s.name in data]
                bed_blk, dia_blk, rec, side_blk = _process_block(
                    data, fracs, avail, target, quality, placement, t_layout, out_layout,
                    gains_t, gains_q, gains_p, q_to_t_c, n, corrs_q, corrs_p, separator,
                )
                core = slice(margin, margin + (b1 - b0))
                bed_w.write(bed_blk[core])
                dia_w.write(dia_blk[core, None])
                side_w.write(side_blk[core])
                if rec.side_dialogue:
                    side_seconds += (b1 - b0) / SR
                rec.start_s, rec.end_s = b0 / SR, b1 / SR
                records.append(rec)
                if on_progress:
                    on_progress((bi + 1) / len(blocks) * 100, f"Block {bi + 1} of {len(blocks)}")
    finally:
        for r in readers.values():
            r.close()

    write_meta_for(bed_path, out_layout.name, total)
    write_meta_for(dia_path, "1.0", total)
    write_meta_for(sides_path, out_layout.name, total)
    report = {
        "quality_source": quality.name,
        "placement_source": placement.name if placement else None,
        "output_layout": out_layout.name,
        "gains_to_target": gains_t,
        "gains_to_quality": gains_q,
        "channel_similarity_to_quality": corrs_q,
        "blocks": [asdict(r) for r in records],
        "fallback_seconds": round(sum(r.end_s - r.start_s for r in records if r.method == "fallback"), 2),
        "separated_seconds": round(sum(r.end_s - r.start_s for r in records if r.separated), 2),
        "side_dialogue_seconds": round(side_seconds, 2),
    }
    (wd / "rebuild_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def _process_block(data, fracs, avail, target, quality, placement, t_layout, out_layout,
                   gains_t, gains_q, gains_p, q_to_t_c, n, corrs_q=None, corrs_p=None, separator=None):
    zeros_bed = np.zeros((n, out_layout.count), np.float32)
    donors_here = [s for s in avail if not s.is_target]
    if target.name not in data:
        return zeros_bed, np.zeros(n, np.float32), BlockRecord(0, 0, "-", None, "fallback", []), zeros_bed.copy()

    def spec(s: Source, layout: Layout, ch: str, gains: dict) -> np.ndarray | None:
        x = candidate(data[s.name], LAYOUTS[s.track.layout], layout, ch)
        if x is None:
            return None
        g = gains.get(s.name, {}).get(ch, 1.0) if gains else 1.0
        return _frac_shift(_stft(x * g), fracs.get(s.name, 0.0))

    # Fallback: no donor for this part of the film -> keep the original target audio.
    if not donors_here:
        T = {c: _stft(data[target.name][:, t_layout.index(c)]) for c in t_layout.channels}
        conv = generic_convert(T, t_layout, out_layout)
        bed = np.stack([_istft(conv[c], n) for c in out_layout.channels], axis=1)
        return bed, np.zeros(n, np.float32), BlockRecord(0, 0, target.name, None, "fallback", [target.name]), \
            zeros_bed.copy()

    # 1) Target dialogue, in the target's own layout.
    dia_chans = ["C"] if t_layout.has("C") else [c for c in ("L", "R") if t_layout.has(c)]
    dia = np.zeros(n, np.float32)
    def own(s: Source, layout: Layout, ch: str) -> np.ndarray:
        return _frac_shift(_stft(data[s.name][:, layout.index(ch)]), fracs.get(s.name, 0.0))

    split_cache: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    separated = False
    D_centre = None

    def split_centre(s: Source) -> tuple[np.ndarray, np.ndarray]:
        """Neural (voice, rest) STFTs of a source's centre channel, aligned like `own`."""
        if s.name not in split_cache:
            layout = LAYOUTS[s.track.layout]
            voice, rest = separator.split(data[s.name][:, layout.index("C")])
            f = fracs.get(s.name, 0.0)
            split_cache[s.name] = (_frac_shift(_stft(voice), f), _frac_shift(_stft(rest), f))
        return split_cache[s.name]

    coherent = [s for s in donors_here if s.phase_ok] or donors_here
    for ch in dia_chans:
        T = _stft(data[target.name][:, t_layout.index(ch)])
        others = [o for o in (spec(s, t_layout, ch, gains_t) for s in coherent) if o is not None]
        if not others:
            continue
        m_c, agree, est = shared_estimate(T, others, complex_out=True)
        # Where two versions agree exactly, the shared sound is known with its phase:
        # subtract it. Elsewhere use a Wiener-style mask from the magnitude estimate,
        # or the neural voice estimate when every version talks at once.
        est = np.minimum(est, np.abs(T))
        d_mask = np.sqrt(np.clip(1.0 - est ** 2 / (np.abs(T) ** 2 + EPS), 0.0, 1.0))
        if separator is not None and ch == "C" and _disagreement(T, agree) > SEP_NEED:
            # Second opinion on how much music-and-effects sits in the target's centre. Where all
            # versions talk at once the cross-version estimate is too high (it still holds other
            # dialogue) and removes target speech; the neural "rest" is accepted only where it is
            # LOWER. A model that misses speech returns a high "rest" and so changes nothing.
            _, rest_t = split_centre(target)
            me_est = np.minimum(est, np.abs(rest_t))
            d_mask_nn = np.sqrt(np.clip(1.0 - me_est ** 2 / (np.abs(T) ** 2 + EPS), 0.0, 1.0))
            D = agree * (T - m_c) + (1.0 - agree) * (d_mask_nn * T)
            separated = True
        else:
            D = agree * (T - m_c) + (1.0 - agree) * (d_mask * T)
        if ch == "C":
            D_centre = D
        d = _istft(D, n)
        dia += d * (1.0 if ch == "C" else 0.7071)
    dia = dia / max(q_to_t_c, 1e-3)  # into the quality source's level

    # 1b) Target dialogue in the other channels (a voice panned towards left, right, the surrounds or above):
    #     kept in the same channel. A panned voice is the centre voice at another level, so a channel counts
    #     only where its leftover follows the centre dialogue closely; it is then rebuilt from the (clean)
    #     centre dialogue at the measured level per frequency, so no codec noise is carried over.
    sides = np.zeros((n, out_layout.count), np.float32)
    side_found = False
    if t_layout.has("C") and D_centre is not None:
        # Judge only 150 Hz - 4 kHz: voices live there, and low-bitrate codecs (E-AC-3 / AC-3 channel
        # coupling) copy high frequencies between channels, which is not a panned voice.
        freqs = np.linspace(0, SR / 2, D_centre.shape[0])
        band = (freqs >= 150) & (freqs <= 4000)
        mag_c = np.abs(D_centre)
        e_c = float(np.sum(mag_c[band] ** 2))
        strong = None
        if e_c > 0:
            strong = np.zeros(mag_c.shape, bool)
            strong[band] = mag_c[band] > np.percentile(mag_c[band], 70)
        for ch in t_layout.channels:
            if ch in ("C", "LFE") or strong is None or strong.sum() < 50:
                continue
            T = own(target, t_layout, ch)
            others = [o for o in (spec(s, t_layout, ch, gains_t) for s in coherent) if o is not None]
            if not others:
                continue
            m_c, agree, est = shared_estimate(T, others, complex_out=True)
            est = np.minimum(est, np.abs(T))
            d_mask = np.sqrt(np.clip(1.0 - est ** 2 / (np.abs(T) ** 2 + EPS), 0.0, 1.0))
            D = agree * (T - m_c) + (1.0 - agree) * (d_mask * T)
            gt = _side_gain(np.abs(D), mag_c, strong)
            if not (gt > 0).any():
                continue
            g = gains_t.get(quality.name, {}).get(ch, 1.0) if quality is not target else 1.0
            d = _istft(gt[None, :] * D_centre, n) / max(g, 1e-3)
            for oc, w in map_channel(ch, out_layout):
                sides[:, out_layout.index(oc)] += w * d
            side_found = True

    # 2) M&E in the quality source's layout (its own dialogue removed where others allow).
    q = quality if quality.name in data else max(avail, key=lambda s: s.score)
    q_layout = LAYOUTS[q.track.layout]
    q_bed: dict[str, np.ndarray] = {}
    used: dict[str, list[str]] = {}
    for ch in q_layout.channels:
        Q = own(q, q_layout, ch)
        others_src = [s for s in avail if s is not q and s.phase_ok] or [s for s in avail if s is not q]
        specs = [(s, spec(s, q_layout, ch, gains_q if q is quality else {})) for s in others_src]
        specs = [(s, o) for s, o in specs if o is not None]
        same = all((corrs_q or {}).get(s.name, {}).get(ch, 0.0) >= SHARED_CORR for s, _ in specs)
        if ch == "LFE" or not specs or (same and q is quality):
            q_bed[ch] = Q
        elif separator is not None and ch == "C":
            _, agree_q, est_q = shared_estimate(Q, [o for _, o in specs], complex_out=True)
            masked = shared_mask(Q, [o for _, o in specs]) * Q
            if _disagreement(Q, agree_q) > SEP_NEED:
                _, rest = split_centre(q)
                # Safety: the neural estimate may only remove more, never add: cap its level at
                # the cross-version estimate and keep the quality source's own phase.
                mag = np.minimum(np.abs(rest), np.minimum(est_q, np.abs(Q)))
                q_bed[ch] = agree_q * masked + (1.0 - agree_q) * (mag * Q / (np.abs(Q) + EPS))
                separated = True
            else:
                q_bed[ch] = masked
        else:
            q_bed[ch] = shared_mask(Q, [o for _, o in specs]) * Q
        used[ch] = [q.name] + [s.name for s, _ in specs]

    # 3) Placement into the output layout.
    p = placement if placement is not None and placement.name in data else None
    if q_layout.name == out_layout.name:
        bed_spec = q_bed
        method_p = None
    elif p is not None and LAYOUTS[p.track.layout].name == out_layout.name:
        p_layout = LAYOUTS[p.track.layout]
        p_bed = {}
        for ch in p_layout.channels:
            P = own(p, p_layout, ch)
            others = [o for o in (spec(s, p_layout, ch, gains_p) for s in avail if s is not p) if o is not None]
            same = all((corrs_p or {}).get(s.name, {}).get(ch, 0.0) >= SHARED_CORR
                       for s in avail if s is not p)
            p_bed[ch] = P if (ch == "LFE" or same or not others) else shared_mask(P, others) * P
        bed_spec = reference_guided(q_bed, q_layout, p_bed, out_layout)
        method_p = p.name
    else:
        bed_spec = generic_convert(q_bed, q_layout, out_layout)
        method_p = None

    bed = np.stack([_istft(bed_spec[c], n) for c in out_layout.channels], axis=1)
    rec = BlockRecord(0, 0, q.name, method_p, "rebuild", [s.name for s in avail],
                      {c: used.get(c, [q.name]) + ([method_p] if method_p else []) for c in out_layout.channels},
                      separated, side_found)
    return bed, dia.astype(np.float32), rec, sides
