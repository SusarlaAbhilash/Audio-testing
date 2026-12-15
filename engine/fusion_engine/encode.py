"""Encode the finished mix. Encoding happens once, at the very end.

flac       lossless, any layout (default; best for home playback)
pcm        24-bit WAV (RF64 for long films)
eac3       E-AC-3 up to 5.1 (FFmpeg's encoder has no 7.1 support)
ac3        AC-3 up to 5.1
stems_714  12 mono 24-bit WAV files named by channel, for licensed Atmos encoders
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .audio.io import DecodedTrack
from .layouts import LAYOUTS
from .tools import ToolError, run

MAX_CHANNELS = {"ac3": 6, "eac3": 6}
DEFAULT_KBPS = {"ac3": 640, "eac3": 1024}


def encode(final: DecodedTrack, codec: str, out_base: str, *, bitrate_kbps: int | None = None,
           duration_s: float | None = None, on_progress: Callable[[float], None] | None = None) -> list[str]:
    layout = LAYOUTS[final.layout]
    if codec in MAX_CHANNELS and layout.count > MAX_CHANNELS[codec]:
        raise ToolError(
            f"{codec.upper()} supports at most 5.1 with the free encoder. Choose FLAC for {layout.name}, "
            "or a 5.1 output.", code="layout_not_supported")
    src_args = ["-hide_banner", "-nostdin", "-y", "-i", final.path,
                "-af", f"channelmap=channel_layout={layout.ffmpeg}"]
    if codec == "flac":
        if layout.count > 8:
            raise ToolError("FLAC holds at most 8 channels. For 7.1.4 choose PCM (WAV) or Atmos stems.",
                            code="layout_not_supported")
        out = out_base + ".flac"
        run("ffmpeg", [*src_args, "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
                       "-compression_level", "8", out])
        return [out]
    if codec == "pcm":
        out = out_base + ".wav"
        run("ffmpeg", [*src_args, "-c:a", "pcm_s24le", "-rf64", "auto", out])
        return [out]
    if codec in ("ac3", "eac3"):
        out = out_base + (".ac3" if codec == "ac3" else ".eac3")
        kbps = bitrate_kbps or DEFAULT_KBPS[codec]
        run("ffmpeg", [*src_args, "-c:a", codec, "-b:a", f"{kbps}k", out])
        return [out]
    if codec == "stems_714":
        outs = []
        Path(out_base + "_stems").mkdir(parents=True, exist_ok=True)
        for i, ch in enumerate(layout.channels):
            out = str(Path(out_base + "_stems") / f"{i + 1:02d}_{ch}.wav")
            run("ffmpeg", ["-hide_banner", "-nostdin", "-y", "-i", final.path,
                           "-af", f"pan=mono|c0=c{i}", "-c:a", "pcm_s24le", out])
            outs.append(out)
        return outs
    raise ValueError(f"Unknown codec {codec!r}")
