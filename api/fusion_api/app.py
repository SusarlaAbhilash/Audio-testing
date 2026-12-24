"""HTTP API (versioned under /api/v1) and the web UI.

Run locally:   fusion serve            -> http://127.0.0.1:8765
On a server:   FUSION_SERVER=1 FUSION_API_TOKEN=... fusion serve --host 0.0.0.0
OpenAPI docs:  /api/docs
"""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from fusion_engine import __version__, hw
from fusion_engine.audio.io import SR, AudioReader, DecodedTrack
from fusion_engine.jobspec import JobSpec
from fusion_engine.mix import _stereo
from fusion_engine.mkvtools import MuxSpec, auto_sync, drift_from_two_points, inspect, preview, propedit
from fusion_engine.rebuild import Source, _read_aligned
from fusion_engine.restore import RestoreUnavailable
from fusion_engine.sync import EditMap
from fusion_engine.tools import ToolError, tool_versions

from .jobs import JobManager
from .settings import settings

MEDIA_EXT = {".mkv", ".mka", ".mp4", ".m4a", ".m2ts", ".ts", ".mov", ".ac3", ".eac3", ".thd", ".dts", ".flac",
             ".wav", ".w64", ".aac", ".opus", ".mp3", ".srt", ".ass", ".sup"}

app = FastAPI(title="AUDIO FUSION", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
manager = JobManager(settings.jobs_dir)


# ---------------------------------------------------------------- errors and auth

@app.exception_handler(PermissionError)
async def _perm(_: Request, exc: PermissionError) -> JSONResponse:
    return JSONResponse({"error": {"code": "forbidden_path", "message": str(exc)}}, status_code=403)


@app.exception_handler(FileNotFoundError)
async def _nf(_: Request, exc: FileNotFoundError) -> JSONResponse:
    return JSONResponse({"error": {"code": "not_found", "message": f"File not found: {exc}"}}, status_code=404)


@app.exception_handler(RestoreUnavailable)
async def _restore_unavailable(request: Request, exc: RestoreUnavailable) -> JSONResponse:
    return JSONResponse({"error": {"code": "restore_unavailable", "message": str(exc)}}, status_code=422)


@app.exception_handler(ToolError)
async def _tool(_: Request, exc: ToolError) -> JSONResponse:
    return JSONResponse({"error": {"code": exc.code, "message": str(exc), "detail": exc.stderr[-1500:]}},
                        status_code=422)


def auth(request: Request) -> None:
    if not settings.token:
        return
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ").strip() or request.query_params.get("token", "")
    if token != settings.token:
        raise HTTPException(401, {"code": "unauthorized", "message": "Sign-in token missing or wrong"})


api = Depends(auth)


def _job(job_id: str):
    job = manager.jobs.get(job_id)
    if not job:
        raise HTTPException(404, {"code": "job_not_found", "message": f"No job {job_id}"})
    return job


# ---------------------------------------------------------------- system

@app.get("/api/v1/health")
def health() -> dict:
    return {"ok": True, "version": __version__}


@app.get("/api/v1/system", dependencies=[api])
def system() -> dict:
    return {**hw.report(str(settings.jobs_dir)), "tools": tool_versions(), "server": settings.server,
            "media_roots": [str(r) for r in settings.media_roots], "version": __version__}


@app.get("/api/v1/fs/list", dependencies=[api])
def fs_list(path: str | None = None) -> dict:
    if not path:
        return {"path": None, "parent": None,
                "entries": [{"name": str(r), "path": str(r), "dir": True} for r in settings.media_roots if r.exists()]}
    p = settings.allowed(path)
    entries = []
    try:
        for child in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
            if child.name.startswith("."):
                continue
            if child.is_dir():
                entries.append({"name": child.name, "path": str(child), "dir": True})
            elif child.suffix.lower() in MEDIA_EXT:
                entries.append({"name": child.name, "path": str(child), "dir": False,
                                "size": child.stat().st_size})
    except PermissionError:
        pass
    parent = str(p.parent)
    try:
        settings.allowed(parent)
    except PermissionError:
        parent = None
    return {"path": str(p), "parent": parent, "entries": entries}


@app.post("/api/v1/uploads", dependencies=[api])
async def upload(file: UploadFile = File(...)) -> dict:
    if not settings.server:
        raise HTTPException(400, {"code": "uploads_off", "message": "Uploads are for server mode; pick files directly."})
    name = Path(file.filename or "upload.bin").name
    dest = settings.uploads_dir / name
    if dest.exists():  # never overwrite an earlier upload (two films with the same name, or hybrid stems)
        dest = settings.uploads_dir / f"{Path(name).stem}-{uuid.uuid4().hex[:8]}{Path(name).suffix}"
    limit = settings.max_upload_gb * 1e9
    written = 0
    with dest.open("wb") as fh:
        while chunk := await file.read(8 * 1024 * 1024):
            written += len(chunk)
            if written > limit:
                fh.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, {"code": "too_large", "message": "File is over the upload limit"})
            fh.write(chunk)
    return {"path": str(dest), "size": written}


# ---------------------------------------------------------------- media tools

class PathIn(BaseModel):
    path: str


class ExtractIn(BaseModel):
    path: str
    track_ids: list[int]
    out_dir: str | None = None


class DriftIn(BaseModel):
    t1_s: float
    offset1_ms: float
    t2_s: float
    offset2_ms: float


class PropeditIn(BaseModel):
    path: str
    track_id: int
    language: str | None = None
    name: str | None = None
    default: bool | None = None
    forced: bool | None = None


class TrackRef(BaseModel):
    file: str
    id: int


class AutoSyncIn(BaseModel):
    reference: TrackRef
    track: TrackRef
    seconds: float = 600.0


class PreviewIn(BaseModel):
    video: TrackRef
    audio: TrackRef
    start_s: float = 60.0
    duration_s: float = 10.0
    delay_ms: float = 0.0


@app.post("/api/v1/media/autosync", dependencies=[api])
def media_autosync(body: AutoSyncIn) -> dict:
    """Measure the delay a track needs to line up with a reference track (first 10 minutes)."""
    ref, trk = settings.allowed(body.reference.file), settings.allowed(body.track.file)
    seconds = float(min(max(body.seconds, 20.0), 1800.0))
    return auto_sync(str(ref), body.reference.id, str(trk), body.track.id, seconds=seconds,
                     work_dir=str(settings.jobs_dir))


@app.post("/api/v1/media/preview", dependencies=[api])
def media_preview(body: PreviewIn) -> FileResponse:
    """A short MP4 (H.264 + stereo AAC) of a video track with an audio track at a delay."""
    import time
    import uuid

    folder = settings.jobs_dir / "previews"
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.mp4"):  # keep the folder small
        if time.time() - old.stat().st_mtime > 3600:
            old.unlink(missing_ok=True)
    out = folder / f"{uuid.uuid4().hex}.mp4"
    preview(str(settings.allowed(body.video.file)), body.video.id, str(settings.allowed(body.audio.file)),
            body.audio.id, str(out), start_s=max(0.0, body.start_s),
            duration_s=float(min(max(body.duration_s, 2.0), 30.0)), delay_ms=body.delay_ms)
    return FileResponse(out, media_type="video/mp4")


class RemoteRestoreIn(BaseModel):
    path: str
    model: str = "audiosr-speech"
    strength: float = 0.5
    above_cutoff_only: bool = True


@app.post("/api/v1/remote/restore", dependencies=[api])
def remote_restore(body: RemoteRestoreIn) -> dict:
    """Hybrid mode, server side: restore a dialogue stem uploaded by a laptop."""
    from fusion_engine.restore.core import ensure_backend

    ensure_backend(body.model)  # fail now, not after queueing, if the model is not installed here
    job = manager.create("restore", {**body.model_dump(), "path": str(settings.allowed(body.path))})
    return {"job_id": job.id}


class RemoteSettingsIn(BaseModel):
    url: str
    token: str = ""


@app.get("/api/v1/settings/remote", dependencies=[api])
def get_remote_settings() -> dict:
    from fusion_engine.remote import load_config

    cfg = load_config(settings.jobs_dir)
    return {"configured": bool(cfg), "url": cfg["url"] if cfg else None}


@app.put("/api/v1/settings/remote", dependencies=[api])
def put_remote_settings(body: RemoteSettingsIn) -> dict:
    """Save the server used for hybrid mode, after checking it answers. The token is never sent back."""
    from fusion_engine.remote import RemoteClient, RemoteError

    if settings.server:
        raise HTTPException(400, {"code": "server_mode", "message": "Hybrid settings belong on the laptop, not the server"})
    url = body.url.strip().rstrip("/")
    if url:
        try:
            info = RemoteClient(url, body.token, timeout=15).request("GET", "/api/v1/system")
        except RemoteError as exc:
            raise HTTPException(400, {"code": exc.code, "message": str(exc)}) from exc
    path = settings.jobs_dir / "remote.json"
    if not url:
        path.unlink(missing_ok=True)
        return {"configured": False}
    path.write_text(json.dumps({"url": url, "token": body.token}), encoding="utf-8")
    return {"configured": True, "url": url, "server_profile": info.get("profile", {}).get("name"),
            "server_gpu": info.get("hardware", {}).get("gpu")}


@app.post("/api/v1/media/inspect", dependencies=[api])
def media_inspect(body: PathIn) -> dict:
    return inspect(settings.allowed(body.path)).model_dump()


@app.post("/api/v1/media/extract", dependencies=[api])
def media_extract(body: ExtractIn) -> dict:
    src = settings.allowed(body.path)
    out = settings.allowed(body.out_dir) if body.out_dir else src.parent / f"{src.stem} - extracted"
    job = manager.create("extract", {"path": str(src), "track_ids": body.track_ids, "out_dir": str(out)})
    return {"job_id": job.id}


@app.post("/api/v1/media/mux", dependencies=[api])
def media_mux(spec: MuxSpec) -> dict:
    settings.allowed(spec.output)
    for t in spec.tracks:
        settings.allowed(t.file)
    job = manager.create("mux", spec.model_dump())
    return {"job_id": job.id}


@app.post("/api/v1/media/drift", dependencies=[api])
def media_drift(body: DriftIn) -> dict:
    d, s = drift_from_two_points(body.t1_s, body.offset1_ms, body.t2_s, body.offset2_ms)
    return {"delay_ms": round(d, 3), "stretch": s}


@app.post("/api/v1/media/propedit", dependencies=[api])
def media_propedit(body: PropeditIn) -> dict:
    propedit(settings.allowed(body.path), body.track_id, language=body.language, name=body.name,
             default=body.default, forced=body.forced)
    return {"ok": True}


# ---------------------------------------------------------------- jobs

@app.post("/api/v1/jobs", dependencies=[api])
def create_job(spec: JobSpec) -> dict:
    for i in spec.inputs:
        settings.allowed(i.file)
    if spec.output.mux_into:
        settings.allowed(spec.output.mux_into)
    if spec.output.output_dir:
        settings.allowed(spec.output.output_dir)
    job = manager.create("fusion", spec.model_dump())
    return {"job_id": job.id}


# ------------------------------------------------------------------ AI dubbing

@app.get("/api/v1/dub/check", dependencies=[api])
def dub_check() -> dict:
    """What dubbing still needs on this computer, and where the models would run."""
    from fusion_engine.dub.backends import check_backends, torch_device

    missing = check_backends("auto")
    dev = "cpu"
    if not missing:
        try:
            dev = torch_device()
        except Exception:
            pass
    return {"missing": missing, "device": dev, "install": "pip install -r requirements-dub.txt"}


@app.post("/api/v1/dub", dependencies=[api])
def create_dub(body: dict) -> dict:
    from fusion_engine.dub.spec import DubSpec

    try:
        spec = DubSpec.model_validate(body)
    except ValueError as exc:
        raise HTTPException(422, {"code": "bad_spec", "message": str(exc)}) from exc
    settings.allowed(spec.input.file)
    if spec.output.mux_into:
        settings.allowed(spec.output.mux_into)
    if spec.output.output_dir:
        settings.allowed(spec.output.output_dir)
    job = manager.create("dub", spec.model_dump())
    return {"job_id": job.id}


def _dub_job(job_id: str):
    job = _job(job_id)
    if job.kind != "dub":
        raise HTTPException(400, {"code": "not_dub", "message": "Not a dubbing job"})
    return job


@app.get("/api/v1/jobs/{job_id}/lines", dependencies=[api])
def dub_lines(job_id: str) -> dict:
    from fusion_engine.dub.pipeline import load_lines

    job = _dub_job(job_id)
    st = job.state()
    data = st.get("data", {})
    return {"status": st.get("status"), "language": data.get("language"), "speakers": data.get("speakers", {}),
            "lines": [ln.as_dict() for ln in load_lines(job.dir)], "layout": data.get("layout"),
            "dialogue_channels": data.get("dialogue_channels", [])}


class LineEdit(BaseModel):
    telugu: str | None = None
    keep_original: bool | None = None
    speaker: str | None = None
    start: float | None = None
    end: float | None = None


@app.patch("/api/v1/jobs/{job_id}/lines/{line_id}", dependencies=[api])
def dub_edit_line(job_id: str, line_id: int, body: LineEdit) -> dict:
    from fusion_engine.dub.pipeline import load_lines, save_lines

    job = _dub_job(job_id)
    if job.state().get("status") in ("running", "queued"):
        raise HTTPException(409, {"code": "running", "message": "Wait until the job pauses or finishes"})
    lines = load_lines(job.dir)
    ln = next((x for x in lines if x.id == line_id), None)
    if not ln:
        raise HTTPException(404, {"code": "no_line", "message": f"No line {line_id}"})
    if body.telugu is not None and body.telugu.strip() != ln.telugu:
        ln.telugu, ln.edited, ln.status = body.telugu.strip(), True, "translated"
    if body.keep_original is not None:
        ln.keep_original = body.keep_original
        if not ln.keep_original and ln.status == "kept":
            ln.status = "translated"
    if body.speaker is not None:
        if body.speaker not in job.state().get("data", {}).get("speakers", {}):
            raise HTTPException(400, {"code": "no_speaker", "message": f"No speaker {body.speaker}"})
        ln.speaker = body.speaker
    if body.start is not None or body.end is not None:
        s, e = body.start if body.start is not None else ln.start, body.end if body.end is not None else ln.end
        if not 0 <= s < e:
            raise HTTPException(400, {"code": "bad_time", "message": "The line must end after it starts"})
        ln.start, ln.end = round(s, 3), round(e, 3)
    save_lines(job.dir, lines)
    return ln.as_dict()


class SpeakerEdit(BaseModel):
    name: str


@app.patch("/api/v1/jobs/{job_id}/speakers/{speaker_id}", dependencies=[api])
def dub_edit_speaker(job_id: str, speaker_id: str, body: SpeakerEdit) -> dict:
    job = _dub_job(job_id)
    p = job.dir / "state.json"
    st = json.loads(p.read_text(encoding="utf-8"))
    sp = st.get("data", {}).get("speakers", {})
    if speaker_id not in sp:
        raise HTTPException(404, {"code": "no_speaker", "message": f"No speaker {speaker_id}"})
    sp[speaker_id]["name"] = body.name.strip() or sp[speaker_id]["name"]
    p.write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")
    return sp[speaker_id]


@app.post("/api/v1/jobs/{job_id}/apply", dependencies=[api])
def dub_apply(job_id: str) -> dict:
    """Create the Telugu voices after review, or apply line edits to a finished dub (changed lines only)."""
    from fusion_engine.dub.pipeline import DubPipeline
    from fusion_engine.dub.spec import DubSpec

    job = _dub_job(job_id)
    st = job.state()
    if st.get("status") in ("running", "queued"):
        raise HTTPException(409, {"code": "running", "message": "The job is already running"})
    if st.get("stages", {}).get("translate", {}).get("status") != "done":
        raise HTTPException(409, {"code": "not_ready", "message": "The lines are not translated yet"})
    DubPipeline(DubSpec.model_validate(job.payload), job.dir).mark_for_rebuild()
    manager.resume(job)
    return {"ok": True}


@app.get("/api/v1/jobs/{job_id}/lines/{line_id}/audio", dependencies=[api])
def dub_line_audio(job_id: str, line_id: int, which: str = Query("telugu", pattern="^(telugu|original)$")
                   ) -> Response:
    """A line's original (English/Hindi) dialogue or its Telugu voice, as a short WAV for the review table."""
    from fusion_engine.dub.pipeline import load_lines

    job = _dub_job(job_id)
    ln = next((x for x in load_lines(job.dir) if x.id == line_id), None)
    if not ln:
        raise HTTPException(404, {"code": "no_line", "message": f"No line {line_id}"})
    if which == "telugu":
        p = job.dir / "voices" / f"{line_id:05d}.wav"
        if not p.exists():
            raise HTTPException(404, {"code": "not_voiced", "message": "This line has no Telugu voice yet"})
        x = sf.read(p, dtype="float32")[0]
    else:
        a, b = max(0.0, ln.start - 0.15), ln.end + 0.15
        src = job.dir / "dialogue.wav"
        y = None
        if Path(str(src) + ".json").exists() and src.exists():  # the separated voice alone: easiest to follow
            with AudioReader(DecodedTrack.load(str(src))) as rd:
                y = rd.read(int(a * SR), int((b - a) * SR))
        elif (job.dir / "dialogue.flac").exists():  # cleaned up: the kept lossless voice track
            p = str(job.dir / "dialogue.flac")
            info = sf.info(p)
            y = sf.read(p, start=int(a * SR), stop=min(info.frames, int(b * SR)), dtype="float32",
                        always_2d=True)[0]
        if y is not None:
            lv = np.asarray(ln.levels or [], dtype=np.float32)
            x = (y * lv[None, :]).sum(axis=1) if lv.size == y.shape[1] and lv.sum() > 0 else y.sum(axis=1)
        else:  # decode the film itself
            from fusion_engine.cleanup import _decode_clip

            t = job.state()["data"]["track"]
            x = _decode_clip(job.payload["input"]["file"], f"0:{t['stream_index']}", a, b - a).mean(axis=1)
    peak = float(np.abs(x).max()) if len(x) else 0.0
    if peak > 0:
        x = x / peak * 0.9
    buf = io.BytesIO()
    sf.write(buf, x.astype(np.float32), SR, format="WAV", subtype="PCM_16")
    return Response(buf.getvalue(), media_type="audio/wav")


@app.get("/api/v1/jobs", dependencies=[api])
def list_jobs() -> list[dict]:
    return manager.list()


@app.get("/api/v1/jobs/{job_id}", dependencies=[api])
def get_job(job_id: str) -> dict:
    job = _job(job_id)
    return {"id": job.id, "kind": job.kind, "payload": job.payload, "state": job.state()}


@app.post("/api/v1/jobs/{job_id}/cancel", dependencies=[api])
def cancel_job(job_id: str) -> dict:
    _job(job_id).cancel.set()
    return {"ok": True}


@app.post("/api/v1/jobs/{job_id}/resume", dependencies=[api])
def resume_job(job_id: str) -> dict:
    job = _job(job_id)
    if job.kind not in ("fusion", "dub"):
        raise HTTPException(400, {"code": "not_resumable", "message": "Only fusion and dubbing jobs can be resumed"})
    manager.resume(job)
    return {"ok": True}


@app.delete("/api/v1/jobs/{job_id}", dependencies=[api])
def delete_job(job_id: str) -> dict:
    """Delete a job's working files (never the user's films or finished outputs)."""
    job = _job(job_id)
    if job.state().get("status") == "running":
        raise HTTPException(409, {"code": "running", "message": "Cancel the job first"})
    shutil.rmtree(job.dir, ignore_errors=True)
    manager.jobs.pop(job_id, None)
    return {"ok": True}


@app.post("/api/v1/jobs/{job_id}/cleanup", dependencies=[api])
def cleanup_job(job_id: str) -> dict:
    """Free disk space: delete the job's working audio but keep its report, timeline and finished files."""
    from fusion_engine.cleanup import cleanup_job_dir

    job = _job(job_id)
    if job.state().get("status") in ("running", "queued"):
        raise HTTPException(409, {"code": "running", "message": "Wait for the job to finish first"})
    if job.kind == "dub":  # keep the lines, voices and music-and-effects needed to edit lines later
        from fusion_engine.dub.pipeline import DubPipeline
        from fusion_engine.dub.spec import DubSpec

        p = DubPipeline(DubSpec.model_validate(job.payload), job.dir)
        freed = p._cleanup()
        p.state["data"]["cleaned"] = {"bytes": freed + p.state["data"].get("cleaned", {}).get("bytes", 0)}
        p._save()
        return {"freed_bytes": freed}
    return {"freed_bytes": cleanup_job_dir(job.dir)}


@app.get("/api/v1/jobs/{job_id}/events", dependencies=[api])
async def job_events(job_id: str, request: Request) -> StreamingResponse:
    job = _job(job_id)
    q: asyncio.Queue = asyncio.Queue()
    entry = (asyncio.get_running_loop(), q)
    job.subscribers.append(entry)

    async def stream():
        try:
            yield f"data: {json.dumps({'type': 'snapshot', 'state': job.state()})}\n\n"
            while not await request.is_disconnected():
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(ev)}\n\n"
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            job.subscribers.remove(entry)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/v1/jobs/{job_id}/report", dependencies=[api])
def job_report(job_id: str) -> dict:
    job = _job(job_id)
    st = job.state()
    rb_path = job.dir / "rebuild_report.json"
    rebuild = json.loads(rb_path.read_text(encoding="utf-8")) if rb_path.exists() else None
    data = st.get("data", {})
    tracks = data.get("tracks", [])
    return {
        "sources": [{"key": t["key"], "file": t["file"], "language": t.get("language"),
                     "codec": t["info"]["codec"], "channels": t["info"]["channels"],
                     "bitrate_kbps": t["info"].get("bitrate_kbps"),
                     "score": data.get("scores", {}).get(t["key"]),
                     "is_target": t["key"] == data.get("target")} for t in tracks],
        "sync": data.get("sync"), "rebuild": rebuild, "mix": data.get("mix"), "qc": data.get("qc"),
        "restore": data.get("restore"), "warnings": st.get("warnings", []),
    }


@app.get("/api/v1/jobs/{job_id}/clip", dependencies=[api])
def job_clip(job_id: str, source: str = Query("output"), start: float = 0.0, duration: float = 10.0) -> Response:
    """A short stereo WAV for A/B listening: 'output', 'original', or a source key (aligned to the target)."""
    job = _job(job_id)
    duration = float(np.clip(duration, 0.5, 30.0))
    s0, n = int(max(0.0, start) * SR), int(duration * SR)
    data = job.state().get("data", {})
    st = job.state()
    if data.get("cleaned"):  # working audio removed: decode from the films and the finished file instead
        from fusion_engine.cleanup import clip_from_files

        try:
            x = clip_from_files(st, source, max(0.0, start), duration)
        except KeyError:
            raise HTTPException(400, {"code": "bad_source", "message": f"Unknown source {source}"}) from None
        except FileNotFoundError as exc:
            raise HTTPException(404, {"code": "file_missing", "message": f"Cannot play this: {exc}"}) from exc
        if x is None:
            raise HTTPException(404, {"code": "not_in_source", "message": "This part is missing in that source"})
    elif source == "output":
        track = DecodedTrack.load(str(job.dir / "final.wav"))
        with AudioReader(track) as r:
            x = _stereo(r.read(s0, n), r.layout)
    elif source in ("original", data.get("target")):
        track = DecodedTrack.load(str(job.dir / f"{data['target']}.wav"))
        with AudioReader(track) as r:
            x = _stereo(r.read(s0, n), r.layout)
    elif source in data.get("sync", {}):
        m = data["sync"][source]
        track = DecodedTrack.load(m["aligned"])
        src = Source(source, track, EditMap.load(m["edit_map"]), 0.0)
        with AudioReader(track) as r:
            blk = _read_aligned(r, src, s0, n)
            if blk is None:
                raise HTTPException(404, {"code": "not_in_source", "message": "This part is missing in that source"})
            x = _stereo(blk, r.layout)
    else:
        raise HTTPException(400, {"code": "bad_source", "message": f"Unknown source {source}"})
    peak = float(np.abs(x).max()) or 1.0
    x = x * min(1.0, 0.95 / peak)
    buf = io.BytesIO()
    sf.write(buf, x, SR, format="WAV", subtype="PCM_16")
    return Response(buf.getvalue(), media_type="audio/wav")


@app.get("/api/v1/jobs/{job_id}/file", dependencies=[api])
def job_file(job_id: str, index: int) -> FileResponse:
    """Download one of the job's outputs (used in server mode and for previews)."""
    outputs = _job(job_id).state().get("outputs", [])
    if not 0 <= index < len(outputs):
        raise HTTPException(404, {"code": "no_output", "message": "No such output"})
    path = Path(outputs[index]["file"])
    return FileResponse(path, filename=path.name)


# ---------------------------------------------------------------- web UI

if settings.web_dir.exists():
    app.mount("/assets", StaticFiles(directory=settings.web_dir / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        candidate = settings.web_dir / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(settings.web_dir / "index.html")
