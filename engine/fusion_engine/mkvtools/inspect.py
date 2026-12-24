"""Inspect a media file: list every track with its codec, language, channels and delay.

MKV files are read with `mkvmerge -J` (its track IDs are the ones mkvextract and
mkvmerge use). Every file is also read with ffprobe for channel layouts,
bitrates and start delays. Other containers (MP4, M2TS...) use ffprobe only.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from ..tools import find_tool, run

MATROSKA_EXT = {".mkv", ".mka", ".mks", ".webm"}


class TrackInfo(BaseModel):
    id: int  # mkvmerge track ID for MKV, else ffprobe stream index
    stream_index: int  # ffprobe stream index (used for decoding)
    type: str  # video | audio | subtitles | other
    codec: str  # short readable name, e.g. "E-AC-3"
    codec_id: str | None = None  # Matroska codec ID, e.g. "A_EAC3"
    language: str | None = None
    name: str | None = None
    channels: int | None = None
    channel_layout: str | None = None
    sample_rate: int | None = None
    bitrate_kbps: float | None = None
    width: int | None = None
    height: int | None = None
    fps: str | None = None
    default: bool = False
    forced: bool = False
    delay_ms: float = 0.0
    atmos: bool = False  # E-AC-3 JOC or TrueHD with Atmos metadata (detected when ffprobe reports it)
    dts_x: bool = False  # DTS-HD MA with DTS:X (or DTS:X IMAX) object data
    spatial: str | None = None  # "Atmos", "DTS:X" or "DTS:X IMAX" when the track carries object/height data
    profile: str | None = None  # the decoder's profile name, e.g. "DTS-HD MA + DTS:X"


class MediaInfo(BaseModel):
    file: str
    container: str
    duration_s: float | None
    tracks: list[TrackInfo]

    def track(self, track_id: int) -> TrackInfo:
        for t in self.tracks:
            if t.id == track_id:
                return t
        raise KeyError(f"No track {track_id} in {self.file}")

    def audio(self) -> list[TrackInfo]:
        return [t for t in self.tracks if t.type == "audio"]


READABLE = {
    "ac3": "AC-3", "eac3": "E-AC-3", "truehd": "TrueHD", "dts": "DTS", "flac": "FLAC",
    "aac": "AAC", "opus": "Opus", "mp3": "MP3", "vorbis": "Vorbis", "hevc": "HEVC",
    "h264": "H.264", "av1": "AV1", "vp9": "VP9", "mpeg2video": "MPEG-2",
    "subrip": "SRT", "ass": "ASS", "hdmv_pgs_subtitle": "PGS", "dvd_subtitle": "VobSub",
}


def _ffprobe(path: str) -> dict:
    # A larger probe: DTS-HD MA / DTS:X extensions are only recognised after the first ~12 MB of the stream;
    # with FFmpeg's default probe size such tracks show as plain "DTS".
    res = run("ffprobe", ["-v", "error", "-probesize", "50M", "-analyzeduration", "20M", "-print_format", "json",
                          "-show_format", "-show_streams", path])
    return json.loads(res.stdout or "{}")


# FFmpeg's DTS profile names -> readable codec. Order matters (longest first).
DTS_PROFILES = [
    ("dts-hd ma + dts:x imax", "DTS-HD MA"), ("dts-hd ma + dts:x", "DTS-HD MA"), ("dts-hd ma", "DTS-HD MA"),
    ("dts-hd hra", "DTS-HD HRA"), ("dts express", "DTS Express"), ("dts 96/24", "DTS 96/24"),
    ("dts-es", "DTS-ES"),
]


def _readable_codec(stream: dict) -> str:
    name = stream.get("codec_name", "unknown")
    readable = READABLE.get(name, name.upper())
    profile = (stream.get("profile") or "").lower()
    if name == "dts":
        for key, label in DTS_PROFILES:
            if key in profile:
                return label
    return readable


def _spatial(stream: dict) -> str | None:
    """Object / height audio carried by the track, as the decoder reports it."""
    profile = (stream.get("profile") or "").lower()
    if "dts:x imax" in profile:
        return "DTS:X IMAX"
    if "dts:x" in profile:
        return "DTS:X"
    if "atmos" in profile or "joc" in profile:
        return "Atmos"
    return None


def _is_atmos(stream: dict) -> bool:
    return _spatial(stream) == "Atmos"


def _kind(codec_type: str | None) -> str:
    return {"video": "video", "audio": "audio", "subtitle": "subtitles"}.get(codec_type or "", "other")


def _from_ffprobe(path: str, data: dict) -> list[TrackInfo]:
    fmt_start = float(data.get("format", {}).get("start_time", 0) or 0)
    tracks = []
    for s in data.get("streams", []):
        kind = _kind(s.get("codec_type"))
        if kind == "other":
            continue
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        br = s.get("bit_rate") or tags.get("bps")
        start = float(s.get("start_time", fmt_start) or fmt_start)
        tracks.append(
            TrackInfo(
                id=int(s["index"]),
                stream_index=int(s["index"]),
                type=kind,
                codec=_readable_codec(s),
                language=tags.get("language"),
                name=tags.get("title"),
                channels=s.get("channels"),
                channel_layout=s.get("channel_layout"),
                sample_rate=int(s["sample_rate"]) if s.get("sample_rate") else None,
                bitrate_kbps=round(float(br) / 1000, 1) if br else None,
                width=s.get("width"),
                height=s.get("height"),
                fps=s.get("r_frame_rate") if kind == "video" else None,
                default=bool((s.get("disposition") or {}).get("default")),
                forced=bool((s.get("disposition") or {}).get("forced")),
                delay_ms=round((start - fmt_start) * 1000, 3),
                atmos=_is_atmos(s),
                dts_x=(_spatial(s) or "").startswith("DTS:X"),
                spatial=_spatial(s),
                profile=s.get("profile"),
            )
        )
    return tracks


def inspect(path: str | Path) -> MediaInfo:
    path = str(path)
    if not Path(path).is_file():
        raise FileNotFoundError(path)
    probe = _ffprobe(path)
    tracks = _from_ffprobe(path, probe)
    duration = probe.get("format", {}).get("duration")
    container = probe.get("format", {}).get("format_name", "unknown")

    if Path(path).suffix.lower() in MATROSKA_EXT and find_tool("mkvmerge"):
        mkv = json.loads(run("mkvmerge", ["-J", path]).stdout or "{}")
        by_index = {t.stream_index: t for t in tracks}
        merged: list[TrackInfo] = []
        for order, mt in enumerate(mkv.get("tracks", [])):
            props = mt.get("properties", {})
            base = by_index.get(order)
            if base is None:
                continue
            base.id = int(mt["id"])
            base.codec_id = props.get("codec_id")
            base.language = props.get("language_ietf") or props.get("language") or base.language
            base.name = props.get("track_name") or base.name
            base.default = bool(props.get("default_track", base.default))
            base.forced = bool(props.get("forced_track", base.forced))
            merged.append(base)
        tracks = merged or tracks
        container = "matroska"

    return MediaInfo(
        file=path,
        container=container,
        duration_s=float(duration) if duration else None,
        tracks=tracks,
    )
