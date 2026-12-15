"""Extract tracks from a file as their original streams, bit for bit (no re-encoding).

MKV: mkvextract, with arguments passed in a JSON options file to avoid quoting
and length limits on Windows. Other containers: FFmpeg stream copy.
A small sidecar JSON next to each output keeps the track's delay and language,
so combining later can restore the timing.
"""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Callable
from pathlib import Path

from ..tools import find_tool, run
from .inspect import MATROSKA_EXT, TrackInfo, inspect

EXT_BY_CODEC_ID = {
    "A_AC3": ".ac3", "A_EAC3": ".eac3", "A_TRUEHD": ".thd", "A_MLP": ".mlp", "A_DTS": ".dts",
    "A_FLAC": ".flac", "A_AAC": ".aac", "A_OPUS": ".opus", "A_VORBIS": ".ogg", "A_MPEG/L3": ".mp3",
    "A_PCM/INT/LIT": ".wav", "V_MPEGH/ISO/HEVC": ".h265", "V_MPEG4/ISO/AVC": ".h264",
    "V_AV1": ".ivf", "V_VP9": ".ivf", "S_TEXT/UTF8": ".srt", "S_TEXT/ASS": ".ass",
    "S_TEXT/SSA": ".ssa", "S_HDMV/PGS": ".sup", "S_VOBSUB": ".idx",
}
EXT_BY_CODEC = {
    "AC-3": ".ac3", "E-AC-3": ".eac3", "TrueHD": ".thd", "DTS": ".dts", "DTS-HD MA": ".dts",
    "FLAC": ".flac", "AAC": ".m4a", "Opus": ".opus", "MP3": ".mp3", "HEVC": ".h265",
    "H.264": ".h264", "SRT": ".srt", "ASS": ".ass", "PGS": ".sup",
}

_PCT = re.compile(r"(\d{1,3})%")


def default_name(src: Path, t: TrackInfo) -> str:
    ext = EXT_BY_CODEC_ID.get(t.codec_id or "", EXT_BY_CODEC.get(t.codec, ".mka"))
    lang = f"_{t.language}" if t.language else ""
    ch = f"_{t.channels}ch" if t.channels else ""
    return f"{src.stem}_track{t.id}{lang}{ch}{ext}"


def extract_tracks(
    path: str | Path,
    track_ids: list[int],
    out_dir: str | Path,
    *,
    names: dict[int, str] | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> list[dict]:
    """Extract the given tracks. Returns one record per output file."""
    src = Path(path)
    info = inspect(src)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    names = names or {}
    plan = []
    for tid in track_ids:
        t = info.track(tid)
        dest = out / names.get(tid, default_name(src, t))
        plan.append((t, dest))

    def progress(line: str) -> None:
        m = _PCT.search(line)
        if m and on_progress:
            on_progress(min(100.0, float(m.group(1))))

    if src.suffix.lower() in MATROSKA_EXT and find_tool("mkvextract"):
        args = [str(src), "tracks"] + [f"{t.id}:{dest}" for t, dest in plan]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
            json.dump(args, fh)
            opt_file = fh.name
        try:
            run("mkvextract", [f"@{opt_file}"], on_line=progress)
        finally:
            Path(opt_file).unlink(missing_ok=True)
    else:
        for t, dest in plan:
            run("ffmpeg", ["-hide_banner", "-y", "-i", str(src), "-map", f"0:{t.stream_index}", "-c", "copy", str(dest)])
        if on_progress:
            on_progress(100.0)

    records = []
    for t, dest in plan:
        meta = {
            "source": str(src), "track_id": t.id, "type": t.type, "codec": t.codec,
            "language": t.language, "name": t.name, "channels": t.channels,
            "delay_ms": t.delay_ms, "default": t.default,
        }
        Path(str(dest) + ".fusion.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        records.append({"file": str(dest), **meta})
    return records
