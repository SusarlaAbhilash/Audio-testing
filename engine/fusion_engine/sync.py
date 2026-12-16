"""Synchronise language versions to the target track's timeline.

Coarse to fine:
 1. Build an alignment signal from dialogue-poor channels (everything except
    the centre), at 8 kHz, and an onset envelope at 100 frames per second.
 2. Find the speed ratio (same speed, PAL 25 vs 23.976, 24 vs 23.976...).
 3. Measure local offsets in sliding windows; jumps mean edits (cuts, inserts).
 4. Group windows into segments with a constant offset: the edit map.
 5. Refine each segment's offset to a fraction of a sample with GCC-PHAT.

The result is an EditMap: for each target time range, where the same audio
sits in the source (in samples, after any speed correction).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import soxr
from scipy.signal import resample_poly

from .audio.io import SR, AudioReader, AudioWriter, DecodedTrack, write_meta_for

ENV_RATE = 100  # envelope frames per second
LOW_SR = 8000

SPEED_CANDIDATES = {
    "same": 1.0,
    "pal_to_film": 25.0 / (24000 / 1001),  # source sped up 4.1% (PAL) -> slow it down
    "film_to_pal": (24000 / 1001) / 25.0,
    "24_to_23976": 24.0 / (24000 / 1001),
    "23976_to_24": (24000 / 1001) / 24.0,
    "25_to_24": 25.0 / 24.0,
    "24_to_25": 24.0 / 25.0,
}


@dataclass
class Segment:
    target_start: int  # samples, target timeline
    target_end: int
    offset: float  # source_sample = target_sample + offset (fractional)
    confidence: float


@dataclass
class EditMap:
    source_file: str
    speed_ratio: float
    speed_name: str
    segments: list[Segment] = field(default_factory=list)
    # How a speed difference was corrected: "none", "resample" (pitch followed speed, as in a
    # normal PAL speed-up) or "timestretch" (the source was sped up with its pitch kept).
    speed_fix: str = "none"

    def save(self, path: str) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str) -> EditMap:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        segs = [Segment(**s) for s in d.pop("segments")]
        return cls(**d, segments=segs)

    def offset_at(self, sample: int) -> tuple[float, float] | None:
        """(offset, confidence) at a target sample, or None if the source lacks that part."""
        for s in self.segments:
            if s.target_start <= sample < s.target_end:
                return s.offset, s.confidence
        return None


# ---------------------------------------------------------------- signals

def alignment_channels(layout_channels: tuple[str, ...]) -> list[int]:
    """Channels used for matching: all except centre and LFE (they carry dialogue / little detail)."""
    idx = [i for i, c in enumerate(layout_channels) if c not in ("C", "LFE")]
    return idx or list(range(len(layout_channels)))


def alignment_weights(layout_channels: tuple[str, ...]) -> np.ndarray:
    """Mixing weights that make every layout fold the same way (7.1 surrounds folded as in a 5.1 downmix).

    Using the same fold for 7.1 and 5.1 sources keeps their alignment signals comparable.
    """
    w = np.zeros(len(layout_channels), np.float32)
    has_back = "BL" in layout_channels
    for i, c in enumerate(layout_channels):
        if c in ("L", "R"):
            w[i] = 1.0
        elif c in ("SL", "SR", "BL", "BR"):
            w[i] = 0.7071 if has_back else 1.0
        elif c.startswith("T"):
            w[i] = 0.5
    if not w.any():
        w[:] = 1.0
    return w


def alignment_mix(block: np.ndarray, layout_channels: tuple[str, ...]) -> np.ndarray:
    return block @ alignment_weights(layout_channels)


def low_rate_signal(track: DecodedTrack, block_s: float = 60.0) -> np.ndarray:
    with AudioReader(track) as r:
        n = int(block_s * SR)
        parts = []
        for s in range(0, r.frames, n):
            x = alignment_mix(r.read(s, min(n, r.frames - s)), r.layout.channels)
            parts.append(resample_poly(x, 1, SR // LOW_SR).astype(np.float32))
    return np.concatenate(parts) if parts else np.zeros(0, np.float32)


def onset_envelope(x: np.ndarray) -> np.ndarray:
    """Spectral flux at ENV_RATE frames per second (robust to level and codec differences)."""
    hop = LOW_SR // ENV_RATE
    win = 256
    n_frames = max(0, (len(x) - win) // hop)
    if n_frames == 0:
        return np.zeros(1, np.float32)
    idx = np.arange(win)[None, :] + hop * np.arange(n_frames)[:, None]
    frames = x[idx] * np.hanning(win)[None, :]
    mag = np.log1p(np.abs(np.fft.rfft(frames, axis=1)) * 10)
    flux = np.maximum(np.diff(mag, axis=0), 0).sum(axis=1)
    flux = np.concatenate([[0.0], flux])
    flux = flux - np.convolve(flux, np.ones(50) / 50, mode="same")  # remove slow trends
    return np.maximum(flux, 0).astype(np.float32)


def xcorr_peak(a: np.ndarray, b: np.ndarray, max_lag: int | None = None) -> tuple[int, float]:
    """Lag L maximising sum a[t] * b[t + L]; returns (L, normalised score)."""
    n = len(a) + len(b)
    nfft = 1 << (n - 1).bit_length()
    a0 = (a - a.mean()) / (a.std() + 1e-9)
    b0 = (b - b.mean()) / (b.std() + 1e-9)
    c = np.fft.irfft(np.conj(np.fft.rfft(a0, nfft)) * np.fft.rfft(b0, nfft), nfft)
    lags = np.concatenate([np.arange(0, len(b)), np.arange(-len(a) + 1, 0)])
    vals = np.concatenate([c[: len(b)], c[nfft - len(a) + 1 :]])
    if max_lag is not None:
        keep = np.abs(lags) <= max_lag
        lags, vals = lags[keep], vals[keep]
    i = int(np.argmax(vals))
    return int(lags[i]), float(vals[i] / min(len(a), len(b)))


def _stretch(env: np.ndarray, ratio: float) -> np.ndarray:
    n = int(len(env) * ratio)
    return np.interp(np.arange(n) / ratio, np.arange(len(env)), env).astype(np.float32)


def detect_speed(env_t: np.ndarray, env_s: np.ndarray) -> tuple[str, float, float]:
    # Compare a long middle chunk of the target to the stretched source.
    L = min(len(env_t), 600 * ENV_RATE)
    mid = max(0, len(env_t) // 2 - L // 2)
    ref = env_t[mid : mid + L]

    def score(ratio: float) -> float:
        return xcorr_peak(ref, _stretch(env_s, ratio) if ratio != 1.0 else env_s)[1]

    best = ("same", 1.0, -1.0)
    for name, ratio in SPEED_CANDIDATES.items():
        sc = score(ratio)
        if sc > best[2]:
            best = (name, ratio, sc)
    if best[1] == 1.0:
        return best
    # Some candidates differ by only 0.1 % (PAL 25/23.976 vs 25/24), too little to tell apart on short or
    # time-stretched material. Search finely around the winner and snap to the nearest named speed.
    grid = best[1] * np.linspace(0.996, 1.004, 81)
    sm = np.convolve([score(r) for r in grid], np.ones(5) / 5, mode="same")
    fine = float(grid[2:-2][int(np.argmax(sm[2:-2]))])
    name = min((n for n, r in SPEED_CANDIDATES.items() if r != 1.0), key=lambda n: abs(SPEED_CANDIDATES[n] - fine))
    return name, SPEED_CANDIDATES[name], score(SPEED_CANDIDATES[name])


def _xcorr_curve(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Normalised cross-correlation of `a` against every position of a longer `b` (values in [-1, 1])."""
    w = len(a)
    n = len(a) + len(b)
    nfft = 1 << (n - 1).bit_length()
    a0 = (a - a.mean()) / (a.std() + 1e-9)
    raw = np.fft.irfft(np.conj(np.fft.rfft(a0, nfft)) * np.fft.rfft(b, nfft), nfft)
    lags = np.arange(0, max(1, len(b) - w + 1))
    cs = np.concatenate([[0.0], np.cumsum(b, dtype=np.float64)])
    cs2 = np.concatenate([[0.0], np.cumsum(b.astype(np.float64) ** 2)])
    mean = (cs[lags + w] - cs[lags]) / w
    var = np.maximum((cs2[lags + w] - cs2[lags]) / w - mean ** 2, 1e-12)
    return lags, raw[: len(lags)] / (w * np.sqrt(var))


def local_offsets(env_t: np.ndarray, env_s: np.ndarray, coarse: int, win_s: float = 30.0,
                  hop_s: float = 10.0, search_s: float = 20.0, near_s: float = 4.0
                  ) -> list[tuple[int, int, float]]:
    """(window centre frame, offset in frames, confidence) for sliding windows.

    Prefers an offset near the previous window's: films change offset only at
    edits, and repeating music can otherwise produce a false match far away.
    """
    win, hop, search = int(win_s * ENV_RATE), int(hop_s * ENV_RATE), int(search_s * ENV_RATE)
    near = int(near_s * ENV_RATE)
    out: list[tuple[int, int, float]] = []
    prev = coarse
    for start in range(0, max(1, len(env_t) - win + 1), hop):
        a = env_t[start : start + win]
        if a.std() < 1e-6:
            continue
        if start + coarse < 0 or start + coarse + win > len(env_s):
            continue  # the matching part of the source is outside the file
        lo = max(0, start + coarse - search)
        b = env_s[lo : start + coarse + win + search]
        if len(b) < win:
            continue
        lags, vals = _xcorr_curve(a, b)
        offs = lo + lags - start
        i_all = int(np.argmax(vals))
        close = np.abs(offs - prev) <= near
        if close.any():
            i_near = int(np.flatnonzero(close)[np.argmax(vals[close])])
            i = i_near if vals[i_near] >= 0.85 * vals[i_all] else i_all
        else:
            i = i_all
        out.append((start + win // 2, int(offs[i]), float(vals[i])))
        prev = int(offs[i])
    return out


def _med(g: list[tuple[int, int, float]]) -> int:
    return int(np.median([q[1] for q in g]))


def segment_offsets(points: list[tuple[int, int, float]], total_frames: int,
                    tol: int = 10, min_conf: float = 0.12) -> list[tuple[int, int, int, float]]:
    """Group windows with the same offset (within `tol` frames).

    Returns rough (start_frame, end_frame, offset_frames, conf); boundaries are
    refined afterwards with `refine_boundaries`.
    """
    if not points:
        return []
    typical = float(np.median([p[2] for p in points]))
    good = [p for p in points if p[2] >= max(min_conf, 0.6 * typical)]
    if not good:
        return []
    groups: list[list[tuple[int, int, float]]] = [[good[0]]]
    for p in good[1:]:
        if abs(p[1] - _med(groups[-1])) <= tol:
            groups[-1].append(p)
        else:
            groups.append([p])
    # A single window that disagrees with matching neighbours on both sides is an outlier.
    cleaned: list[list[tuple[int, int, float]]] = []
    for i, g in enumerate(groups):
        if (len(g) == 1 and 0 < i < len(groups) - 1
                and abs(_med(groups[i - 1]) - _med(groups[i + 1])) <= tol):
            continue
        if cleaned and abs(_med(cleaned[-1]) - _med(g)) <= tol:
            cleaned[-1].extend(g)
        else:
            cleaned.append(g)
    segs = []
    for i, g in enumerate(cleaned):
        start = 0 if i == 0 else (cleaned[i - 1][-1][0] + g[0][0]) // 2
        end = total_frames if i == len(cleaned) - 1 else (g[-1][0] + cleaned[i + 1][0][0]) // 2
        segs.append((start, end, _med(g), float(np.median([q[2] for q in g]))))
    return segs


def _local_score(env_t: np.ndarray, env_s: np.ndarray, t0: int, w: int, off: int) -> float:
    a = env_t[t0 : t0 + w]
    s0 = t0 + off
    if s0 < 0 or s0 + w > len(env_s) or a.std() < 1e-6:
        return float("nan")
    b = env_s[s0 : s0 + w]
    if b.std() < 1e-6:
        return float("nan")
    return float(np.corrcoef(a, b)[0, 1])


def refine_boundaries(env_t: np.ndarray, env_s: np.ndarray,
                      segs: list[tuple[int, int, int, float]], search: int = 3000,
                      w: int = 150, step: int = 10) -> list[tuple[int, int, int, float]]:
    """Move each boundary between two offsets to where the better-matching offset changes."""
    out = [list(s) for s in segs]
    for i in range(1, len(out)):
        prev, cur = out[i - 1], out[i]
        lo = max(prev[0], cur[0] - search)
        hi = min(cur[1] - w, cur[0] + search)
        best_t, best_score = cur[0], -np.inf
        prefs = []
        for t in range(lo, max(lo + 1, hi), step):
            a = _local_score(env_t, env_s, t, w, int(prev[2]))
            b = _local_score(env_t, env_s, t, w, int(cur[2]))
            prefs.append((t, (0 if np.isnan(a) else a) - (0 if np.isnan(b) else b)))
        # Boundary = split point maximising (prev wins before) + (cur wins after).
        if prefs:
            vals = np.array([p[1] for p in prefs])
            csum = np.concatenate([[0], np.cumsum(vals)])
            total = csum[-1]
            for k in range(len(prefs) + 1):
                score = csum[k] - (total - csum[k])
                if score > best_score:
                    best_score = score
                    best_t = prefs[k - 1][0] + w // 2 if k > 0 else lo
        prev[1] = cur[0] = int(best_t)
    return [(int(a), int(b), int(c), float(d)) for a, b, c, d in out]


def find_gaps(env_t: np.ndarray, env_s: np.ndarray, segs: list[tuple[int, int, int, float]],
              w: int = 300, step: int = 100, min_corr: float = 0.02,
              min_len: int = 400) -> list[tuple[int, int, int, float]]:
    """Cut out parts of the target that do not match the source (inserted scenes, missing audio)."""
    result = []
    for s0, s1, off, conf in segs:
        bad = []
        for t in range(s0, max(s0 + 1, s1 - w + 1), step):
            sc = _local_score(env_t, env_s, t, w, off)
            active = env_t[t : t + w].std() > 1e-3
            bad.append(active and (np.isnan(sc) or sc < min_corr))
        cur = s0
        k = 0
        while k < len(bad):
            if bad[k]:
                j = k
                while j < len(bad) and bad[j]:
                    j += 1
                g0, g1 = s0 + k * step, min(s1, s0 + (j - 1) * step + w)
                if g1 - g0 >= min_len:
                    if g0 > cur:
                        result.append((cur, g0, off, conf))
                    cur = g1
                k = j
            else:
                k += 1
        if s1 > cur:
            result.append((cur, s1, off, conf))
    return result


def gcc_phat(a: np.ndarray, b: np.ndarray, lo: int, hi: int) -> float:
    """Fractional lag L in [lo, hi] with b[t + L] ~ a[t] (PHAT weighting, parabolic peak)."""
    n = len(a) + len(b)
    nfft = 1 << (n - 1).bit_length()
    A = np.fft.rfft(a, nfft)
    B = np.fft.rfft(b, nfft)
    R = np.conj(A) * B
    R /= np.abs(R) + 1e-12
    cc = np.fft.irfft(R, nfft)
    lags = np.arange(lo, hi + 1)
    vals = np.take(cc, lags, mode="wrap")
    i = int(np.argmax(vals))
    if 0 < i < len(vals) - 1:
        y0, y1, y2 = vals[i - 1], vals[i], vals[i + 1]
        denom = y0 - 2 * y1 + y2
        frac = 0.5 * (y0 - y2) / denom if denom != 0 else 0.0
    else:
        frac = 0.0
    return float(lags[i] + frac)


def refine_offset(t_reader: AudioReader, s_reader: AudioReader, start: int, end: int,
                  coarse_offset: int, probes: int = 6, seconds: float = 3.0) -> tuple[float, float]:
    """Sub-sample offset for one segment: median of GCC-PHAT over several probes."""
    n = int(seconds * SR)
    span = end - start - n
    if span <= 0:
        return float(coarse_offset), 0.0
    tl, sl = t_reader.layout.channels, s_reader.layout.channels
    shift = 2048
    results = []
    for p in np.linspace(start, start + span, probes).astype(int):
        a = alignment_mix(t_reader.read(int(p), n), tl)
        b = alignment_mix(s_reader.read(int(p + coarse_offset - shift), n + 2 * shift), sl)
        if a.std() < 1e-5 or b.std() < 1e-5:
            continue
        lag = gcc_phat(a, b, 0, 2 * shift)
        results.append(coarse_offset - shift + lag)
    if not results:
        return float(coarse_offset), 0.0
    arr = np.array(results)
    med = float(np.median(arr))
    spread = float(np.median(np.abs(arr - med)))
    return med, spread


def refine_boundary_fine(t_reader: AudioReader, s_reader: AudioReader, boundary: int,
                         off_prev: float, off_cur: float, search_s: float = 1.5,
                         win_s: float = 0.08, step_s: float = 0.01) -> int:
    """Place a cut between two offsets to within ~10 ms, using full-rate audio."""
    lo = max(0, int(boundary - search_s * SR))
    n = int(2 * search_s * SR)
    tl, sl = t_reader.layout.channels, s_reader.layout.channels
    a = alignment_mix(t_reader.read(lo, n), tl)
    bp = alignment_mix(s_reader.read(lo + int(round(off_prev)), n), sl)
    bc = alignment_mix(s_reader.read(lo + int(round(off_cur)), n), sl)
    w, st = int(win_s * SR), int(step_s * SR)
    diffs, times = [], []
    for k in range(0, n - w, st):
        x = a[k : k + w]
        if x.std() < 1e-5:
            diffs.append(0.0)
        else:
            ep = np.mean((x - bp[k : k + w]) ** 2)
            ec = np.mean((x - bc[k : k + w]) ** 2)
            diffs.append(float(np.log((ec + 1e-9) / (ep + 1e-9))))  # > 0: previous offset fits better
        times.append(lo + k + w // 2)
    if not diffs:
        return boundary
    v = np.clip(np.array(diffs), -3, 3)
    csum = np.concatenate([[0.0], np.cumsum(v)])
    scores = csum - (csum[-1] - csum)
    k = int(np.argmax(scores))
    return int(times[k - 1] if k > 0 else lo)


def resample_speed(track: DecodedTrack, ratio: float, out_path: str, block_s: float = 30.0,
                   on_progress: Callable[[float], None] | None = None) -> DecodedTrack:
    """Stretch a whole source by `ratio` (resampling, pitch follows speed, as in a PAL speed-up)."""
    with AudioReader(track) as r, AudioWriter(out_path, r.layout.count) as w:
        rs = soxr.ResampleStream(SR, SR * ratio, r.layout.count, dtype="float32", quality="VHQ")
        n = int(block_s * SR)
        written = 0
        for s in range(0, r.frames, n):
            last = s + n >= r.frames
            y = rs.resample_chunk(r.read(s, min(n, r.frames - s)), last=last)
            w.write(y)
            written += len(y)
            if on_progress:
                on_progress(min(100.0, (s + n) / r.frames * 100))
    out = write_meta_for(out_path, track.layout, written, track.source_file, track.stream_index)
    return out


# ---------------------------------------------------------------- pitch-corrected speed changes

def _log_spectrum(x: np.ndarray, sr: int = SR, f_lo: float = 100.0, f_hi: float = 8000.0,
                  bins_per_octave: int = 96) -> np.ndarray:
    """Long-term average spectrum on a fine log-frequency grid, with the broad slope removed."""
    from scipy.signal import welch

    f, p = welch(x, fs=sr, nperseg=16384, noverlap=8192)
    n = int(np.log2(f_hi / f_lo) * bins_per_octave)
    grid = f_lo * 2 ** (np.arange(n) / bins_per_octave)
    db = 10 * np.log10(np.interp(grid, f, p) + 1e-20)
    return db - np.convolve(db, np.ones(48) / 48, mode="same")  # keep the peaks (pitch), drop the tilt


def pitch_was_kept(target: DecodedTrack, source: DecodedTrack, ratio: float, seconds: float = 60.0) -> bool:
    """True if `source` was sped up or slowed down WITHOUT changing its pitch.

    A normal PAL speed-up raises the pitch by the same 4%: the source's spectrum is then shifted
    and matches the target only after resampling. A pitch-corrected source already matches the
    target's spectrum as it is.
    """
    n = int(seconds * SR)
    with AudioReader(target) as tr, AudioReader(source) as sr_:
        t0 = max(0, tr.frames // 2 - n // 2)
        s0 = max(0, int(t0 / ratio))
        a = alignment_mix(tr.read(t0, n), tr.layout.channels)
        b = alignment_mix(sr_.read(s0, int(n / ratio)), sr_.layout.channels)
    if a.std() < 1e-5 or b.std() < 1e-5:
        return False
    lt = _log_spectrum(a)
    as_is = _log_spectrum(b)
    resampled = _log_spectrum(soxr.resample(b, SR, SR * ratio, quality="HQ"))
    c_as_is = float(np.corrcoef(lt, as_is)[0, 1])
    c_resampled = float(np.corrcoef(lt, resampled)[0, 1])
    return c_as_is > c_resampled + 0.05


def timestretch_speed(track: DecodedTrack, ratio: float, out_path: str) -> DecodedTrack:
    """Change duration by `ratio` while keeping pitch (Rubber Band, else FFmpeg's atempo)."""
    from .tools import ToolError, run

    tempo = 1.0 / ratio
    base = ["-hide_banner", "-nostdin", "-y", "-i", track.path]
    tail = ["-c:a", "pcm_f32le", "-f", "wav", "-rf64", "auto", out_path]
    try:
        run("ffmpeg", [*base, "-af", f"rubberband=tempo={tempo:.9f}:transients=crisp:window=standard", *tail])
    except ToolError:
        run("ffmpeg", [*base, "-af", f"atempo={tempo:.9f}", *tail])
    import soundfile as sf

    frames = sf.info(out_path).frames
    # FFmpeg keeps the decoded file's column order, so the same channel mapping applies.
    out = DecodedTrack(out_path, track.layout, list(track.order), int(frames), track.source_file, track.stream_index)
    out.save_meta()
    return out


def build_edit_map(
    target: DecodedTrack,
    source: DecodedTrack,
    work_dir: str,
    *,
    on_progress: Callable[[float, str], None] | None = None,
) -> tuple[EditMap, DecodedTrack]:
    """Align `source` to `target`. Returns the edit map and the (possibly speed-corrected) source."""
    def prog(p: float, msg: str) -> None:
        if on_progress:
            on_progress(p, msg)

    prog(2, "Building alignment signals")
    env_t = onset_envelope(low_rate_signal(target))
    env_s = onset_envelope(low_rate_signal(source))
    prog(30, "Detecting speed")
    speed_name, ratio, _ = detect_speed(env_t, env_s)
    speed_fix = "none"
    if ratio != 1.0:
        corrected = str(Path(work_dir) / (Path(source.path).stem + f"_speed{ratio:.5f}.wav"))
        if pitch_was_kept(target, source, ratio):
            prog(35, f"Correcting speed ({speed_name}, pitch was kept: time-stretching)")
            source = timestretch_speed(source, ratio, corrected)
            speed_fix = "timestretch"
        else:
            prog(35, f"Correcting speed ({speed_name})")
            source = resample_speed(source, ratio, corrected,
                                    on_progress=lambda p: prog(35 + p * 0.3, "Correcting speed"))
            speed_fix = "resample"
        env_s = onset_envelope(low_rate_signal(source))
    prog(70, "Measuring offsets")
    coarse, _ = xcorr_peak(env_t, env_s)
    # Window length scales with the clip: 30 s windows for films, shorter for short test clips.
    dur_s = len(env_t) / ENV_RATE
    win_s = float(np.clip(dur_s / 6, 5.0, 30.0))
    points = local_offsets(env_t, env_s, coarse, win_s=win_s, hop_s=win_s / 3)
    groups = segment_offsets(points, len(env_t))
    if not groups:
        groups = [(0, len(env_t), coarse, 0.0)]
    groups = refine_boundaries(env_t, env_s, groups)
    # Second, finer pass (0.6 s windows every 20 ms) around each cut.
    groups = refine_boundaries(env_t, env_s, groups, search=300, w=60, step=2)
    groups = find_gaps(env_t, env_s, groups)
    segments = []
    hop = SR // ENV_RATE
    coherent = speed_fix != "timestretch"  # a time-stretched source is not sample-coherent
    with AudioReader(target) as tr, AudioReader(source) as sr_:
        for gi, (f0, f1, off_frames, conf) in enumerate(groups):
            s0, s1 = f0 * hop, min(target.frames, f1 * hop)
            if coherent:
                fine, spread = refine_offset(tr, sr_, s0, s1, off_frames * hop)
                conf = conf if spread < 2 else conf * 0.5
            else:
                fine = float(off_frames * hop)
            segments.append(Segment(int(s0), int(s1), float(fine), float(conf)))
            prog(75 + 20 * (gi + 1) / len(groups), "Refining offsets")
        # Place each cut precisely where two segments touch (needs sample-coherent audio).
        for i in range(1, len(segments)):
            a, b = segments[i - 1], segments[i]
            if coherent and a.target_end == b.target_start:
                cut = refine_boundary_fine(tr, sr_, b.target_start, a.offset, b.offset)
                cut = int(np.clip(cut, a.target_start + SR, b.target_end - SR))
                a.target_end = b.target_start = cut
    em = EditMap(source.source_file, ratio, speed_name, segments, speed_fix)
    return em, source
