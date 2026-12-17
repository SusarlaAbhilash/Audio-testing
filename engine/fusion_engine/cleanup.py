"""Free disk space after a job: remove the large working audio, keep everything needed to review it.

A finished job's folder holds a decoded (uncompressed, 32-bit float) copy of every track plus aligned copies,
stems and the final mix: tens of GB for a film. Once the outputs are written, only these are kept:
state.json, the edit maps, the sidecar JSON files, logs, and every file listed in the job's outputs.
The job page still works afterwards: the compare player decodes short clips on demand from the original
films and the finished file (see ``clip_from_files``).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

from .audio.io import SR
from .sync import EditMap
from .tools import require_tool

AUDIO_SUFFIXES = {".wav", ".w64", ".flac", ".raw", ".f32", ".mka", ".ac3", ".eac3", ".thd"}


def cleanup_job_dir(job_dir: str | Path) -> int:
    """Delete working audio in a job folder. Returns the number of bytes freed. Outputs are never touched."""
    job_dir = Path(job_dir)
    state_path = job_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    keep = {Path(o["file"]).resolve() for o in state.get("outputs", []) if o.get("file")}
    freed = 0
    for p in job_dir.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in AUDIO_SUFFIXES:
            continue
        if p.resolve() in keep:
            continue
        try:
            size = p.stat().st_size
            p.unlink()
            freed += size
        except OSError:
            pass  # in use (e.g. being played): leave it
    if state_path.exists():
        state.setdefault("data", {})["cleaned"] = {"bytes": freed + state.get("data", {}).get("cleaned", {}).get("bytes", 0)}
        state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return freed


def _decode_clip(file: str, stream: str, start_s: float, dur_s: float, af: str | None = None) -> np.ndarray:
    """Decode a stereo float clip with FFmpeg. `stream` is an FFmpeg map spec such as '0:1' or '0:a:0'."""
    pad = 0.0
    if start_s < 0:
        pad, dur_s, start_s = -start_s, max(0.0, dur_s + start_s), 0.0
    filters = "aresample=48000" + (f",{af}" if af else "")
    # -ss and -t before -i: they count in the source's own time, before any speed change.
    cmd = [require_tool("ffmpeg"), "-v", "error", "-ss", f"{start_s:.6f}", "-t", f"{dur_s:.6f}", "-i", file,
           "-map", stream, "-af", filters, "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    out = subprocess.run(cmd, capture_output=True, check=False)
    if out.returncode != 0 and af and af.startswith("rubberband="):  # FFmpeg without rubberband
        tempo = af.split("=")[2].split(":")[0]
        return _decode_clip(file, stream, start_s - pad if pad else start_s, dur_s + pad, f"atempo={tempo}")
    if out.returncode != 0:
        raise FileNotFoundError(out.stderr.decode(errors="replace").strip() or f"Cannot read {file}")
    x = np.frombuffer(out.stdout, dtype=np.float32).reshape(-1, 2)
    if pad:
        x = np.concatenate([np.zeros((int(pad * SR), 2), np.float32), x])
    return x


def clip_from_files(state: dict, source: str, start_s: float, dur_s: float) -> np.ndarray | None:
    """A stereo clip for the compare player when the working audio has been cleaned up.

    'output' comes from the finished audio file (or MKV), 'original' from the dialogue film, and a donor key
    from its own film, mapped onto the target timeline with its edit map and speed fix.
    Returns None if that part is missing in the source.
    """
    data = state.get("data", {})
    tracks = {t["key"]: t for t in data.get("tracks", [])}
    n = int(dur_s * SR)

    def fit(x: np.ndarray) -> np.ndarray:
        return x[:n] if len(x) >= n else np.concatenate([x, np.zeros((n - len(x), 2), np.float32)])

    if source == "output":
        outs = state.get("outputs", [])
        o = next((o for o in outs if o["kind"] == "audio"), None) or next((o for o in outs if o["kind"] == "mkv"), None)
        if not o:
            raise FileNotFoundError("This job has no finished audio file to play")
        return fit(_decode_clip(o["file"], "0:a:0", start_s, dur_s))
    key = data.get("target") if source == "original" else source
    if key not in tracks:
        raise KeyError(source)
    t = tracks[key]
    stream = f"0:{t['info']['stream_index']}"
    if key == data.get("target"):
        return fit(_decode_clip(t["file"], stream, start_s, dur_s))
    m = data.get("sync", {}).get(key)
    if not m:
        raise KeyError(source)
    em = EditMap.load(m["edit_map"])
    at = em.offset_at(int(start_s * SR) + n // 2)
    if at is None:
        return None
    ratio = em.speed_ratio or 1.0
    aligned_start = start_s + at[0] / SR  # on the speed-corrected timeline
    src_start, src_dur = aligned_start / ratio, dur_s / ratio
    af = None
    if abs(ratio - 1.0) > 1e-6:
        if em.speed_fix == "timestretch":  # the same stretcher the pipeline used, if this FFmpeg has it
            af = f"rubberband=tempo={1.0 / ratio:.9f}:transients=crisp:window=standard"
        else:  # resampled: slow down and lower the pitch together, as the pipeline did
            af = f"asetrate={SR / ratio:.6f},aresample={SR}"
    return fit(_decode_clip(t["file"], stream, src_start, src_dur + 0.05, af))
