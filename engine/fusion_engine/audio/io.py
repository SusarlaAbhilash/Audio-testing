"""Decode audio tracks to 48 kHz float files and read them in chunks.

Films are long (one 7.1 track of a 2-hour film is about 11 GB as float32), so
nothing is ever loaded whole: files are decoded to 32-bit float RF64 WAV (no 4 GB limit)
and read block by block.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from ..layouts import LAYOUTS, Layout, from_channel_count, normalise_source_channels
from ..tools import ToolError, run

SR = 48000

# FFmpeg layout name -> its channel names, in order.
FFMPEG_LAYOUT_CHANNELS = {
    "mono": ["FC"],
    "stereo": ["FL", "FR"],
    "2.1": ["FL", "FR", "LFE"],
    "3.0": ["FL", "FR", "FC"],
    "4.0": ["FL", "FR", "FC", "BC"],
    "quad": ["FL", "FR", "BL", "BR"],
    "5.0": ["FL", "FR", "FC", "BL", "BR"],
    "5.0(side)": ["FL", "FR", "FC", "SL", "SR"],
    "5.1": ["FL", "FR", "FC", "LFE", "BL", "BR"],
    "5.1(side)": ["FL", "FR", "FC", "LFE", "SL", "SR"],
    "6.1": ["FL", "FR", "FC", "LFE", "BC", "SL", "SR"],
    "6.1(back)": ["FL", "FR", "FC", "LFE", "BL", "BR", "BC"],
    "7.1": ["FL", "FR", "FC", "LFE", "BL", "BR", "SL", "SR"],
    "7.1(wide)": ["FL", "FR", "FC", "LFE", "BL", "BR", "FLC", "FRC"],
    "7.1(wide-side)": ["FL", "FR", "FC", "LFE", "FLC", "FRC", "SL", "SR"],
    "7.1.4": ["FL", "FR", "FC", "LFE", "BL", "BR", "SL", "SR", "TFL", "TFR", "TBL", "TBR"],
}


@dataclass
class DecodedTrack:
    path: str
    layout: str  # internal layout name
    order: list[int]  # for each internal channel, its column in the file
    frames: int
    source_file: str
    stream_index: int

    def save_meta(self) -> None:
        Path(self.path + ".json").write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str) -> DecodedTrack:
        return cls(**json.loads(Path(path + ".json").read_text(encoding="utf-8")))


# Layouts decoded through a pan filter into 7.1: DTS-ES / 6.1 (one back-centre surround, split equally to the
# two back surrounds at -3 dB each, so its level and position are kept).
PAN_TO_71 = {
    "6.1": "pan=7.1|FL=FL|FR=FR|FC=FC|LFE=LFE|BL=0.7071*BC|BR=0.7071*BC|SL=SL|SR=SR",
    "6.1(back)": "pan=7.1|FL=FL|FR=FR|FC=FC|LFE=LFE|BL=0.7071*BC|BR=0.7071*BC|SL=BL|SR=BR",
}


def _source_layout(channel_layout: str | None, channels: int) -> tuple[Layout, list[int]]:
    cl = (channel_layout or "").strip()
    names = FFMPEG_LAYOUT_CHANNELS.get(cl)
    if names and len(names) == channels:
        if channels == 8 and ("FLC" in names or "FRC" in names):
            # "7.1(wide)" / "7.1(wide-side)": some DTS-HD 7.1 tracks are labelled this way. The pair beside the
            # centre is used as the surround pair the layout is missing.
            missing = ["SL", "SR"] if "SL" not in names else ["BL", "BR"]
            names = [missing[0] if n == "FLC" else missing[1] if n == "FRC" else n for n in names]
        if channels in (6, 8, 2, 1, 12):
            return normalise_source_channels(names)
    return from_channel_count(channels), list(range(channels))


def _pan_filter(channel_layout: str | None, channels: int) -> str | None:
    cl = (channel_layout or "").strip()
    if cl in PAN_TO_71:
        return PAN_TO_71[cl]
    if channels == 7:  # unnamed 7-channel audio: assume 6.1
        return PAN_TO_71["6.1"]
    return None


_TIME = re.compile(r"out_time_us=(\d+)")


def decode_track(
    file: str,
    stream_index: int,
    out_path: str,
    *,
    channels: int,
    channel_layout: str | None,
    duration_s: float | None = None,
    on_progress: Callable[[float], None] | None = None,
    max_seconds: float | None = None,
) -> DecodedTrack:
    """Decode one audio stream to 48 kHz float32 RF64 WAV, in its original channel order.

    `max_seconds` decodes only the beginning (used for quick measurements such as auto-sync).
    """
    pan = _pan_filter(channel_layout, channels)
    if pan:
        layout, order = LAYOUTS["7.1"], list(range(8))
    else:
        layout, order = _source_layout(channel_layout, channels)
    pre = f"{pan}," if pan else ""

    def progress(line: str) -> None:
        m = _TIME.search(line)
        if m and on_progress and duration_s:
            on_progress(min(100.0, int(m.group(1)) / 1e6 / duration_s * 100))

    base = ["-hide_banner", "-nostdin", "-y", "-i", file, "-map", f"0:{stream_index}", "-vn", "-sn",
            "-c:a", "pcm_f32le", "-f", "wav", "-rf64", "auto", "-progress", "pipe:1", "-nostats"]
    if max_seconds:
        base += ["-t", f"{max_seconds:.3f}"]
    try:
        run("ffmpeg", [*base, "-af", f"{pre}aresample={SR}:resampler=soxr", out_path], on_line=progress)
    except ToolError:
        # FFmpeg builds without soxr: use the default high-quality resampler.
        run("ffmpeg", [*base, *(["-af", pan] if pan else []), "-ar", str(SR), out_path], on_line=progress)
    info = sf.info(out_path)
    track = DecodedTrack(out_path, layout.name, order, int(info.frames), file, stream_index)
    track.save_meta()
    return track


class AudioReader:
    """Random-access block reader returning channels in internal layout order.

    Reads outside the file return silence, so callers can ask for negative
    offsets or past the end without special cases.
    """

    def __init__(self, track: DecodedTrack) -> None:
        self.track = track
        self.layout: Layout = LAYOUTS[track.layout]
        self._f = sf.SoundFile(track.path, "r")
        self.frames = self._f.frames

    def close(self) -> None:
        self._f.close()

    def __enter__(self) -> AudioReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def read(self, start: int, n: int) -> np.ndarray:
        out = np.zeros((n, self.layout.count), dtype=np.float32)
        s0, s1 = max(0, start), min(self.frames, start + n)
        if s1 > s0:
            self._f.seek(s0)
            data = self._f.read(s1 - s0, dtype="float32", always_2d=True)
            out[s0 - start : s0 - start + len(data)] = data[:, self.track.order]
        return out


class AudioWriter:
    def __init__(self, path: str, channels: int) -> None:
        self.path = path
        self._f = sf.SoundFile(path, "w", samplerate=SR, channels=channels, format="RF64", subtype="FLOAT")

    def write(self, block: np.ndarray) -> None:
        self._f.write(block.astype(np.float32, copy=False))

    def close(self) -> None:
        self._f.close()

    def __enter__(self) -> AudioWriter:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def write_meta_for(path: str, layout: str, frames: int, source_file: str = "", stream_index: int = -1) -> DecodedTrack:
    lay = LAYOUTS[layout]
    t = DecodedTrack(path, layout, list(range(lay.count)), frames, source_file, stream_index)
    t.save_meta()
    return t
