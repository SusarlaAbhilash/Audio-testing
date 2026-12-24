"""Job manager: a queue that runs one heavy job at a time, with live events.

Kinds of work:
  fusion   a full AUDIO FUSION job (engine pipeline, resumable)
  extract  media tools: extract tracks
  mux      media tools: combine tracks into a new MKV
  dub      AI dubbing into Telugu (engine dub pipeline, resumable, pauses for review)
One job runs at a time so a laptop stays usable; the rest wait in the queue.
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from fusion_engine.jobspec import JobSpec
from fusion_engine.mkvtools import MuxSpec, extract_tracks, mux
from fusion_engine.pipeline import Pipeline


class Job:
    def __init__(self, job_id: str, kind: str, payload: dict, folder: Path) -> None:
        self.id = job_id
        self.kind = kind
        self.payload = payload
        self.dir = folder
        self.cancel = threading.Event()
        self.subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
        self.simple_state: dict[str, Any] = {"status": "queued", "progress": 0.0, "message": "", "outputs": [],
                                             "error": None}

    # ---- state (fusion jobs keep theirs in state.json, written by the pipeline)
    def state(self) -> dict:
        if self.kind in ("fusion", "dub"):
            p = self.dir / "state.json"
            if p.exists():
                try:
                    st = json.loads(p.read_text(encoding="utf-8"))
                    st.setdefault("progress", 0.0)
                    return st
                except json.JSONDecodeError:
                    pass
            return {"status": self.simple_state["status"], "progress": 0.0, "stages": {}, "outputs": [],
                    "error": None, "spec": self.payload}
        return self.simple_state

    def summary(self) -> dict:
        st = self.state()
        spec = self.payload if self.kind == "fusion" else {}
        title = ""
        if self.kind == "fusion" and spec.get("inputs"):
            first = next((i for i in spec["inputs"] if i.get("role") == "dialogue"), spec["inputs"][0])
            title = Path(first["file"]).stem
        elif self.kind == "dub":
            title = "Telugu dub · " + Path(self.payload.get("input", {}).get("file", "")).stem
        elif self.kind == "extract":
            title = Path(self.payload.get("path", "")).name
        elif self.kind == "mux":
            title = Path(self.payload.get("output", "")).name
        elif self.kind == "restore":
            title = "Hybrid restoration · " + Path(self.payload.get("path", "")).name
        return {"id": self.id, "kind": self.kind, "title": title, "status": st.get("status"),
                "progress": st.get("progress", 0.0), "created": json.loads(
                    (self.dir / "job.json").read_text(encoding="utf-8")).get("created")}

    def publish(self, event: dict) -> None:
        for loop, q in list(self.subscribers):
            loop.call_soon_threadsafe(q.put_nowait, event)


class JobManager:
    def __init__(self, jobs_dir: Path) -> None:
        self.dir = jobs_dir
        self.jobs: dict[str, Job] = {}
        self.q: queue.Queue[str] = queue.Queue()
        self._load()
        threading.Thread(target=self._worker, daemon=True, name="fusion-worker").start()

    def _load(self) -> None:
        for meta in sorted(self.dir.glob("*/job.json")):
            d = json.loads(meta.read_text(encoding="utf-8"))
            job = Job(d["id"], d["kind"], d["payload"], meta.parent)
            if job.kind in ("fusion", "dub"):
                st = job.state()
                if st.get("status") in ("running", "queued"):
                    # The app stopped while this job ran: it can be resumed from its last finished stage.
                    st["status"] = "interrupted"
                    for s in st.get("stages", {}).values():
                        if s.get("status") == "running":
                            s["status"] = "waiting"
                    (job.dir / "state.json").write_text(json.dumps(st, indent=2), encoding="utf-8")
            else:
                job.simple_state = d.get("state", job.simple_state)
                if job.simple_state["status"] in ("running", "queued"):
                    job.simple_state["status"] = "interrupted"
            self.jobs[job.id] = job

    def create(self, kind: str, payload: dict) -> Job:
        job_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        folder = self.dir / job_id
        folder.mkdir(parents=True)
        (folder / "job.json").write_text(json.dumps({"id": job_id, "kind": kind, "payload": payload,
                                                     "created": time.time()}, indent=2), encoding="utf-8")
        job = Job(job_id, kind, payload, folder)
        self.jobs[job_id] = job
        self.q.put(job_id)
        return job

    def resume(self, job: Job) -> None:
        job.cancel.clear()
        self.q.put(job.id)

    def list(self) -> list[dict]:
        return sorted((j.summary() for j in self.jobs.values()), key=lambda s: s["created"] or 0, reverse=True)

    # ---- worker
    def _worker(self) -> None:
        while True:
            job = self.jobs.get(self.q.get())
            if job is None or job.cancel.is_set():
                continue
            try:
                if job.kind == "fusion":
                    self._run_fusion(job)
                elif job.kind == "dub":
                    self._run_dub(job)
                else:
                    self._run_tool(job)
            except Exception:  # never let one job stop the worker
                (job.dir / "error.log").write_text(traceback.format_exc(), encoding="utf-8")

    def _run_fusion(self, job: Job) -> None:
        spec = JobSpec.model_validate(job.payload)
        Pipeline(spec, job.dir, on_event=job.publish, cancel=job.cancel).run()

    def _run_dub(self, job: Job) -> None:
        from fusion_engine.dub.pipeline import DubPipeline
        from fusion_engine.dub.spec import DubSpec

        DubPipeline(DubSpec.model_validate(job.payload), job.dir, on_event=job.publish, cancel=job.cancel).run()

    def _save_simple(self, job: Job) -> None:
        meta = json.loads((job.dir / "job.json").read_text(encoding="utf-8"))
        meta["state"] = job.simple_state
        (job.dir / "job.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    def _run_restore(self, job: Job, prog) -> tuple[list[dict], dict]:
        """Hybrid mode, server side: restore an uploaded dialogue stem."""
        from fusion_engine.audio.io import decode_track
        from fusion_engine.encode import encode
        from fusion_engine.mkvtools import inspect
        from fusion_engine.restore import restore_dialogue

        p = job.payload
        info = inspect(p["path"])
        t = info.audio()[0]
        src = decode_track(p["path"], t.stream_index, str(job.dir / "dialogue.wav"), channels=t.channels or 1,
                           channel_layout=t.channel_layout)
        if src.layout != "1.0":
            raise ValueError("Hybrid restoration expects a mono dialogue stem")
        out = str(job.dir / "dialogue_restored.wav")
        report = restore_dialogue(src, out, model=p.get("model", "audiosr-speech"), strength=p.get("strength", 0.5),
                                  above_cutoff_only=p.get("above_cutoff_only", True),
                                  on_progress=lambda pct, m: prog(pct * 0.95))
        from fusion_engine.audio.io import DecodedTrack

        files = encode(DecodedTrack.load(out), "flac", str(job.dir / "dialogue_restored"))
        Path(p["path"]).unlink(missing_ok=True)  # the upload is no longer needed
        return [{"kind": "restored", "file": files[0]}], report

    def _run_tool(self, job: Job) -> None:
        st = job.simple_state
        st.update(status="running", progress=0.0, error=None)
        self._save_simple(job)

        def prog(p: float) -> None:
            st["progress"] = round(p, 1)
            job.publish({"type": "progress", "progress": st["progress"]})

        try:
            if job.kind == "extract":
                p = job.payload
                recs = extract_tracks(p["path"], p["track_ids"], p["out_dir"], on_progress=prog)
                st["outputs"] = [{"kind": "track", "file": r["file"]} for r in recs]
            elif job.kind == "mux":
                res = mux(MuxSpec.model_validate(job.payload), on_progress=prog)
                st["outputs"] = [{"kind": "mkv", "file": res["output"]}]
            elif job.kind == "restore":
                st["outputs"], st["report"] = self._run_restore(job, prog)
            st.update(status="done", progress=100.0)
        except Exception as exc:
            st.update(status="failed", error={"code": getattr(exc, "code", "failed"), "message": str(exc),
                                              "stderr": getattr(exc, "stderr", "")})
        self._save_simple(job)
        job.publish({"type": "job", "status": st["status"], "error": st["error"], "outputs": st["outputs"]})
