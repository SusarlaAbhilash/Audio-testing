"""Quick helpers for the Combine screen: measure a track's delay, and render a short preview.

auto_sync: decodes only the first minutes of two tracks and runs the sync engine on them,
           then converts the result into the delay to enter for the track in a mux.
preview:   renders a 10 s, browser-playable MP4 (H.264 + stereo AAC) of a video track with
           an audio track at a chosen delay, to check sync by eye and ear.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from ..audio.io import SR, decode_track
from ..tools import ToolError, run
from .inspect import inspect


def auto_sync(ref_file: str, ref_id: int, file: str, track_id: int, *, seconds: float = 600.0,
              work_dir: str | None = None) -> dict:
    """Delay (ms) to give `file:track_id` in a mux so it lines up with `ref_file:ref_id`.

    The result already accounts for both tracks' own start delays inside their files.
    """
    from ..sync import build_edit_map  # local import keeps module import light

    ref_info, trk_info = inspect(ref_file), inspect(file)
    ref, trk = ref_info.track(ref_id), trk_info.track(track_id)
    if ref.type != "audio" or trk.type != "audio":
        raise ValueError("Auto-sync compares two audio tracks")
    with tempfile.TemporaryDirectory(dir=work_dir) as td:
        a = decode_track(ref_file, ref.stream_index, str(Path(td) / "ref.wav"), channels=ref.channels or 2,
                         channel_layout=ref.channel_layout, max_seconds=seconds)
        b = decode_track(file, trk.stream_index, str(Path(td) / "trk.wav"), channels=trk.channels or 2,
                         channel_layout=trk.channel_layout, max_seconds=seconds * 1.05)
        em, _ = build_edit_map(a, b, td)
    if not em.segments:
        raise ValueError("Could not find matching audio in the two tracks")
    seg = max(em.segments, key=lambda s: s.target_end - s.target_start)
    # source_sample = ref_sample + offset: positive offset means the track's content comes later
    # in its own stream, so it must start earlier (negative delay), and vice versa.
    delay_ms = (ref.delay_ms - trk.delay_ms) - seg.offset * 1000.0 / SR
    note = None
    if em.speed_ratio != 1.0:
        note = ("The two tracks run at different speeds (e.g. PAL vs film). A delay alone cannot fix that: "
                "use a fusion job, which corrects the speed.")
    elif len(em.segments) > 1:
        note = "The tracks differ by an edit (a cut or added scene); the delay fits the longest matching part."
    return {"delay_ms": round(delay_ms, 1), "confidence": round(seg.confidence, 2), "speed": em.speed_name,
            "speed_fix": em.speed_fix, "segments": len(em.segments), "measured_seconds": seconds, "note": note}


def preview(video_file: str, video_id: int, audio_file: str, audio_id: int, out_path: str, *,
            start_s: float = 60.0, duration_s: float = 10.0, delay_ms: float = 0.0) -> str:
    """Write a short MP4 to check sync. Audio content at time t plays at t + delay."""
    v = inspect(video_file).track(video_id)
    a = inspect(audio_file).track(audio_id)
    if v.type != "video" or a.type != "audio":
        raise ValueError("Preview needs one video track and one audio track")
    a_start = start_s - delay_ms / 1000.0
    pad_ms = 0.0
    if a_start < 0:
        pad_ms, a_start = -a_start * 1000.0, 0.0
    afilter = "aresample=48000"
    if pad_ms:
        afilter += f",adelay=delays={pad_ms:.0f}:all=1"
    common = ["-hide_banner", "-nostdin", "-y",
              "-ss", f"{start_s:.3f}", "-i", video_file, "-ss", f"{a_start:.3f}", "-i", audio_file,
              "-map", f"0:{v.stream_index}", "-map", f"1:{a.stream_index}", "-t", f"{duration_s:.3f}",
              "-vf", "scale=-2:480", "-pix_fmt", "yuv420p", "-af", afilter, "-ac", "2",
              "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]
    for venc in (["-c:v", "libx264", "-preset", "veryfast", "-crf", "28"], ["-c:v", "libopenh264", "-b:v", "1500k"]):
        try:
            run("ffmpeg", [*common, *venc, out_path])
            return out_path
        except ToolError as exc:
            last = exc
    raise ToolError("This FFmpeg has no H.264 encoder for previews (libx264 or libopenh264).",
                    code="no_preview_encoder", stderr=last.stderr)
