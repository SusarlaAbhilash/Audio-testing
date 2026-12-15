"""Combine tracks from several files into a new MKV (no re-encoding), and edit track settings.

Delays: positive values shift a track later. A negative value is applied by
delaying every other track instead, so nothing is cut from the start.
Drift: a stretch ratio fixes timing that slowly drifts over the film. It is for
small drifts only; a 4% PAL speed difference must be resampled by the engine.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, Field

from ..tools import ToolError, run
from .extract import _PCT
from .inspect import inspect


class MuxTrack(BaseModel):
    file: str
    id: int = 0  # track ID inside that file (0 for single-track files)
    language: str | None = None
    name: str | None = None
    delay_ms: float = 0.0
    stretch: float | None = Field(default=None, description="Timestamp ratio for drift correction, e.g. 1.0001")
    default: bool | None = None
    forced: bool | None = None


class MuxSpec(BaseModel):
    output: str
    tracks: list[MuxTrack] = Field(description="Tracks in the order they appear in the output")
    title: str | None = None
    chapters_from: str | None = Field(default=None, description="File whose chapters to keep (default: first file)")
    keep_attachments: bool = True


def drift_from_two_points(t1_s: float, offset1_ms: float, t2_s: float, offset2_ms: float) -> tuple[float, float]:
    """Given the offset measured at two times, return (delay_ms, stretch) for mkvmerge --sync.

    mkvmerge maps a timestamp ts to ts * stretch + delay.
    """
    if t2_s == t1_s:
        raise ValueError("The two measuring points must be at different times")
    slope = (offset2_ms - offset1_ms) / ((t2_s - t1_s) * 1000.0)
    stretch = 1.0 + slope
    delay = offset1_ms - slope * t1_s * 1000.0
    return delay, stretch


def _fmt_ms(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


def build_args(spec: MuxSpec) -> list[str]:
    files: list[str] = []
    for t in spec.tracks:
        if t.file not in files:
            files.append(t.file)
    infos = {f: inspect(f) for f in files}
    chapters_file = spec.chapters_from or files[0]

    min_delay = min((t.delay_ms for t in spec.tracks), default=0.0)
    shift = -min_delay if min_delay < 0 else 0.0

    args: list[str] = ["-o", spec.output]
    if spec.title:
        args += ["--title", spec.title]
    order: list[str] = []
    for fidx, f in enumerate(files):
        info = infos[f]
        chosen = [t for t in spec.tracks if t.file == f]
        ids_by_type: dict[str, list[int]] = {"video": [], "audio": [], "subtitles": []}
        for t in chosen:
            kind = info.track(t.id).type
            if kind in ids_by_type:
                ids_by_type[kind].append(t.id)
        for kind, flag_yes, flag_no in (
            ("video", "--video-tracks", "--no-video"),
            ("audio", "--audio-tracks", "--no-audio"),
            ("subtitles", "--subtitle-tracks", "--no-subtitles"),
        ):
            ids = ids_by_type[kind]
            args += [flag_yes, ",".join(map(str, ids))] if ids else [flag_no]
        if f != chapters_file:
            args += ["--no-chapters"]
        if not spec.keep_attachments or fidx > 0:
            args += ["--no-attachments"]
        for t in chosen:
            tid = t.id
            if t.language:
                args += ["--language", f"{tid}:{t.language}"]
            if t.name is not None:
                args += ["--track-name", f"{tid}:{t.name}"]
            if t.default is not None:
                args += ["--default-track-flag", f"{tid}:{'yes' if t.default else 'no'}"]
            if t.forced is not None:
                args += ["--forced-display-flag", f"{tid}:{'yes' if t.forced else 'no'}"]
            delay = t.delay_ms + shift
            if delay or t.stretch:
                sync = f"{tid}:{_fmt_ms(delay)}"
                if t.stretch:
                    sync += f",{t.stretch:.9f}"
                args += ["--sync", sync]
        args.append(f)
    for t in spec.tracks:
        order.append(f"{files.index(t.file)}:{t.id}")
    args += ["--track-order", ",".join(order)]
    return args


def mux(spec: MuxSpec, *, on_progress: Callable[[float], None] | None = None) -> dict:
    out = Path(spec.output)
    for t in spec.tracks:
        if Path(t.file).resolve() == out.resolve():
            raise ValueError("The output must be a new file, not one of the inputs")
    args = build_args(spec)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(args, fh)
        opt_file = fh.name

    def progress(line: str) -> None:
        m = _PCT.search(line)
        if m and on_progress:
            on_progress(min(100.0, float(m.group(1))))

    try:
        run("mkvmerge", [f"@{opt_file}"], on_line=progress)
    finally:
        Path(opt_file).unlink(missing_ok=True)

    # Verify the result before reporting success.
    result = inspect(out)
    if len(result.tracks) < len(spec.tracks):
        raise ToolError(
            f"Output has {len(result.tracks)} tracks, expected {len(spec.tracks)}", code="verify_failed"
        )
    return {"output": str(out), "tracks": [t.model_dump() for t in result.tracks], "duration_s": result.duration_s}


def propedit(
    path: str | Path,
    track_id: int,
    *,
    language: str | None = None,
    name: str | None = None,
    default: bool | None = None,
    forced: bool | None = None,
) -> None:
    """Change track settings in place, without rewriting the file (mkvpropedit).

    This is the one tool that edits a file in place; the UI asks before using it.
    """
    selector = f"track:{track_id + 1}"  # mkvpropedit numbers tracks from 1
    args = [str(path), "--edit", selector]
    if language:
        args += ["--set", f"language={language}"]
    if name is not None:
        args += ["--set", f"name={name}"]
    if default is not None:
        args += ["--set", f"flag-default={1 if default else 0}"]
    if forced is not None:
        args += ["--set", f"flag-forced={1 if forced else 0}"]
    run("mkvpropedit", args)
