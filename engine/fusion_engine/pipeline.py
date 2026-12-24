"""Run a fusion job: stages with checkpoints, progress events and cancellation.

Stages: inspect -> decode -> analyze -> sync -> rebuild -> [restore] -> mix
        -> encode -> qc -> mux
Each finished stage is recorded in state.json, so a stopped job resumes from
the last finished stage instead of starting again.
"""

from __future__ import annotations

import json
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path

from . import hw
from .analyze import score_source
from .audio.io import SR, DecodedTrack, decode_track
from .encode import encode
from .jobspec import JobSpec
from .layouts import LAYOUTS
from .mix import mix
from .mkvtools import MuxSpec, MuxTrack, inspect, mux
from .qc import check
from .rebuild import Source, rebuild
from .remote import RemoteError
from .restore import RestoreUnavailable, restore_dialogue
from .sync import EditMap, build_edit_map
from .tools import ToolError

STAGES = [
    ("inspect", "Inspect files", 1),
    ("decode", "Decode tracks", 10),
    ("analyze", "Score sources", 4),
    ("sync", "Sync and edit map", 15),
    ("rebuild", "Best-source rebuild and upmix", 40),
    ("restore", "AI dialogue restoration", 10),
    ("mix", "Mix and match loudness", 6),
    ("encode", "Encode", 8),
    ("qc", "Quality checks", 3),
    ("mux", "Mux into MKV", 3),
]

Event = dict
EventFn = Callable[[Event], None]


class JobCancelled(Exception):
    pass


class Pipeline:
    def __init__(self, spec: JobSpec, job_dir: str | Path, *, on_event: EventFn | None = None,
                 cancel: threading.Event | None = None) -> None:
        self.spec = spec
        self.dir = Path(job_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.on_event = on_event or (lambda e: None)
        self.cancel = cancel or threading.Event()
        self.state_path = self.dir / "state.json"
        self.state: dict = self._load_state()
        info = hw.probe(str(self.dir))
        self.profile = hw.choose_profile(info, spec.execution.profile)

    # ------------------------------------------------------------ state
    def _load_state(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {
            "spec": self.spec.model_dump(),
            "status": "queued",
            "stages": {k: {"label": lbl, "status": "waiting", "progress": 0.0, "message": ""} for k, lbl, _ in STAGES},
            "data": {},
            "outputs": [],
            "error": None,
            "created": time.time(),
        }

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def overall_progress(self) -> float:
        total = sum(w for _, _, w in STAGES)
        done = 0.0
        for k, _, w in STAGES:
            st = self.state["stages"][k]
            if st["status"] in ("done", "skipped"):
                done += w
            elif st["status"] == "running":
                done += w * st["progress"] / 100
        return round(done / total * 100, 1)

    def _emit(self, stage: str, status: str | None = None, progress: float | None = None, message: str | None = None
              ) -> None:
        st = self.state["stages"][stage]
        if status:
            st["status"] = status
        if progress is not None:
            st["progress"] = round(float(progress), 1)
        if message is not None:
            st["message"] = message
        self.state["progress"] = self.overall_progress()
        self._save()
        self.on_event({"type": "stage", "stage": stage, **st, "overall": self.state["progress"]})

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise JobCancelled()

    # ------------------------------------------------------------ run
    def run(self) -> dict:
        self.state["status"] = "running"
        self.state["error"] = None
        self._save()
        try:
            for key, _, _ in STAGES:
                st = self.state["stages"][key]
                if st["status"] in ("done", "skipped"):
                    continue
                self._check_cancel()
                self._emit(key, "running", 0, "")
                result = getattr(self, f"_stage_{key}")()
                self._emit(key, "skipped" if result == "skipped" else "done", 100)
                if result == "stop":
                    break
            self.state["status"] = "done"
            if not self.spec.execution.keep_working_files:
                self._save()
                from .cleanup import cleanup_job_dir

                freed = cleanup_job_dir(self.dir)
                self.state.setdefault("data", {})["cleaned"] = {"bytes": freed}
        except JobCancelled:
            self.state["status"] = "cancelled"
        except (ToolError, RestoreUnavailable, ValueError, FileNotFoundError, RemoteError) as exc:
            self._fail(exc, getattr(exc, "code", "job_failed"))
        except Exception as exc:  # unexpected: keep the traceback in the job folder
            (self.dir / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
            self._fail(exc, "internal_error")
        self._save()
        self.on_event({"type": "job", "status": self.state["status"], "error": self.state["error"],
                       "outputs": self.state["outputs"], "overall": self.overall_progress()})
        return self.state

    def _fail(self, exc: Exception, code: str) -> None:
        running = [k for k, _, _ in STAGES if self.state["stages"][k]["status"] == "running"]
        for k in running:
            self.state["stages"][k]["status"] = "failed"
        self.state["status"] = "failed"
        self.state["error"] = {"code": code, "message": str(exc), "stderr": getattr(exc, "stderr", "")}

    # ------------------------------------------------------------ stages
    def _stage_inspect(self) -> None:
        tracks = []
        for i, inp in enumerate(self.spec.inputs):
            info = inspect(inp.file)
            t = info.track(inp.track)
            if t.type != "audio":
                raise ValueError(f"Track {inp.track} of {inp.file} is not an audio track")
            tracks.append({"key": f"src{i}", "file": inp.file, "track": inp.track, "role": inp.role,
                           "language": inp.language or t.language, "info": t.model_dump(),
                           "duration_s": info.duration_s})
        dlg = self.spec.dialogue_input()
        target_idx = self.spec.inputs.index(dlg)
        self.state["data"]["tracks"] = tracks
        self.state["data"]["target"] = f"src{target_idx}"
        self._save()

    def _tracks(self) -> list[dict]:
        return self.state["data"]["tracks"]

    def _stage_decode(self) -> None:
        tracks = self._tracks()
        for i, t in enumerate(tracks):
            out = str(self.dir / f"{t['key']}.wav")
            if Path(out + ".json").exists():
                continue
            info = t["info"]
            self._check_cancel()
            decode_track(t["file"], info["stream_index"], out, channels=info["channels"],
                         channel_layout=info.get("channel_layout"), duration_s=t.get("duration_s"),
                         on_progress=lambda p, i=i: self._emit("decode", progress=(i + p / 100) / len(tracks) * 100,
                                                               message=f"Track {i + 1} of {len(tracks)}"))

    def _decoded(self, key: str) -> DecodedTrack:
        return DecodedTrack.load(str(self.dir / f"{key}.wav"))

    def _stage_analyze(self) -> None:
        scores = {}
        for t in self._tracks():
            info = t["info"]
            sc = score_source(self._decoded(t["key"]), info["codec"], info.get("bitrate_kbps"), info["channels"])
            scores[t["key"]] = sc.as_dict()
        self.state["data"]["scores"] = scores

    def _stage_sync(self) -> None:
        target_key = self.state["data"]["target"]
        target = self._decoded(target_key)
        donors = [t for t in self._tracks() if t["key"] != target_key]
        maps = {}
        for i, t in enumerate(donors):
            self._check_cancel()
            em, aligned = build_edit_map(
                target, self._decoded(t["key"]), str(self.dir),
                on_progress=lambda p, m, i=i: self._emit("sync", progress=(i + p / 100) / len(donors) * 100, message=m))
            path = str(self.dir / f"{t['key']}.editmap.json")
            em.save(path)
            maps[t["key"]] = {"edit_map": path, "aligned": aligned.path, "speed": em.speed_name,
                              "speed_fix": em.speed_fix, "segments": len(em.segments)}
        self.state["data"]["sync"] = maps

    def _sources(self) -> tuple[Source, list[Source]]:
        d = self.state["data"]
        names = {t["key"]: f"{t.get('language') or t['key']} ({Path(t['file']).name})" for t in self._tracks()}
        target = Source(names[d["target"]], self._decoded(d["target"]), None,
                        d["scores"][d["target"]]["score"], is_target=True)
        donors = []
        for key, m in d.get("sync", {}).items():
            stretched = m.get("speed_fix") == "timestretch"
            # A time-stretched source carries stretching artefacts: prefer other sources for sound quality.
            score = d["scores"][key]["score"] - (15.0 if stretched else 0.0)
            donors.append(Source(names[key], DecodedTrack.load(m["aligned"]), EditMap.load(m["edit_map"]),
                                 score, phase_ok=not stretched))
        return target, donors

    def _me_name(self) -> str | None:
        """Source name of the input chosen to supply the music and effects (None: best-scored source)."""
        i = self.spec.me_source
        if i is None or not (0 <= i < len(self._tracks())):
            return None
        t = self._tracks()[i]
        return f"{t.get('language') or t['key']} ({Path(t['file']).name})"

    def _output_format(self) -> tuple[str, int | None]:
        """The codec and bitrate to write; resolves 'match' from the main track (follow_input, else dialogue)."""
        out = self.spec.output
        if out.codec != "match":
            return out.codec, out.bitrate_kbps
        from .encode import match_format

        tracks = self._tracks()
        i = out.follow_input if out.follow_input is not None and 0 <= out.follow_input < len(tracks) else None
        t = tracks[i] if i is not None else next(t for t in tracks if t["key"] == self.state["data"]["target"])
        codec, kbps, note = match_format(t["info"]["codec"], t["info"].get("bitrate_kbps"),
                                         LAYOUTS[self.spec.output.layout].count)
        self.state["data"]["format"] = {"follows": t["key"], "source_codec": t["info"]["codec"], "codec": codec,
                                        "bitrate_kbps": kbps, "note": note}
        return codec, kbps

    def _stage_rebuild(self) -> None:
        target, donors = self._sources()
        separator = None
        if self.spec.separation.enabled:
            from .separate import SeparationUnavailable, Separator

            try:
                separator = Separator(self.spec.separation.model)
            except SeparationUnavailable as exc:
                # Do no harm: rebuild without it and say why.
                self.state.setdefault("warnings", []).append(f"Neural centre clean-up skipped: {exc}")
        try:
            rep = rebuild(target, donors, LAYOUTS[self.spec.output.layout], str(self.dir),
                          upmix_mode=self.spec.upmix.mode, block_seconds=self.profile.block_seconds,
                          on_progress=lambda p, m: self._emit("rebuild", progress=p, message=m),
                          cancelled=self.cancel.is_set, separator=separator, prefer_quality=self._me_name())
        except Exception as exc:
            from .separate import SeparationUnavailable

            if separator is None or not isinstance(exc, SeparationUnavailable):
                raise
            self.state.setdefault("warnings", []).append(f"Neural centre clean-up skipped: {exc}")
            rep = rebuild(target, donors, LAYOUTS[self.spec.output.layout], str(self.dir),
                          upmix_mode=self.spec.upmix.mode, block_seconds=self.profile.block_seconds,
                          on_progress=lambda p, m: self._emit("rebuild", progress=p, message=m),
                          cancelled=self.cancel.is_set, prefer_quality=self._me_name())
        finally:
            if separator is not None:
                separator.close()
        self.state["data"]["rebuild"] = {k: v for k, v in rep.items() if k != "blocks"}

    def _restore_remote(self, out: str, start_s: float = 0.0, seconds: float | None = None) -> dict:
        """Hybrid mode: restore the dialogue stem (or a window of it) on the configured server."""
        import numpy as np

        from .audio.io import AudioReader, AudioWriter, decode_track, write_meta_for
        from .remote import RemoteClient, RemoteError, load_config

        cfg = load_config(self.dir.parent)
        if not cfg:
            raise RemoteError("Hybrid mode needs a server: add its address on the System page "
                              "(or set FUSION_REMOTE_URL and FUSION_REMOTE_TOKEN).", "remote_not_configured")
        r = self.spec.dialogue_restoration
        dia = DecodedTrack.load(str(self.dir / "dialogue.wav"))
        send = str(self.dir / "dialogue_send.wav")
        with AudioReader(dia) as rd, AudioWriter(send, 1) as w:
            s0 = int(start_s * SR)
            n = int(seconds * SR) if seconds else rd.frames
            x = rd.read(s0, min(n, rd.frames - s0))
            w.write(x.astype(np.float32))
        flac = encode(write_meta_for(send, "1.0", len(x)), "flac", str(self.dir / "dialogue_send"))[0]
        got = str(self.dir / "dialogue_restored_remote.flac")
        report = RemoteClient(cfg["url"], cfg.get("token", "")).restore(
            flac, got, model=r.model, strength=r.strength, above_cutoff_only=r.above_cutoff_only,
            on_progress=lambda p, m: self._emit("restore", progress=p, message=m), cancelled=self.cancel.is_set)
        decode_track(got, 0, out, channels=1, channel_layout="mono")
        report["where"] = "server"
        return report

    def _stage_restore(self) -> str | None:
        r = self.spec.dialogue_restoration
        if not r.enabled:
            return "skipped"
        if self.spec.execution.where == "hybrid":
            if r.preview_seconds:
                out = str(self.dir / "dialogue_restored_preview.wav")
                self.state["data"]["restore"] = self._restore_remote(out, r.preview_start, r.preview_seconds)
                self._make_preview_files(r.preview_start, r.preview_seconds)
                for k in ("mix", "encode", "qc", "mux"):
                    self.state["stages"][k]["status"] = "skipped"
                    self.state["stages"][k]["message"] = "Preview only"
                return "stop"
            try:
                self.state["data"]["restore"] = self._restore_remote(str(self.dir / "dialogue_restored.wav"))
            except RemoteError as exc:
                # Do no harm: finish the film with the plain dialogue and say why.
                self.state.setdefault("warnings", []).append(f"Hybrid AI restoration skipped: {exc}")
                (self.dir / "dialogue_restored.wav").unlink(missing_ok=True)
                return "skipped"
            return None
        dia = DecodedTrack.load(str(self.dir / "dialogue.wav"))
        if r.preview_seconds:
            out = str(self.dir / "dialogue_restored_preview.wav")
            rep = restore_dialogue(dia, out, model=r.model, strength=r.strength,
                                   above_cutoff_only=r.above_cutoff_only, preview_start=r.preview_start,
                                   preview_seconds=r.preview_seconds,
                                   on_progress=lambda p, m: self._emit("restore", progress=p, message=m))
            self.state["data"]["restore"] = rep
            self._make_preview_files(r.preview_start, r.preview_seconds)
            for k in ("mix", "encode", "qc", "mux"):
                self.state["stages"][k]["status"] = "skipped"
                self.state["stages"][k]["message"] = "Preview only"
            return "stop"
        out = str(self.dir / "dialogue_restored.wav")
        try:
            rep = restore_dialogue(dia, out, model=r.model, strength=r.strength,
                                   above_cutoff_only=r.above_cutoff_only,
                                   on_progress=lambda p, m: self._emit("restore", progress=p, message=m))
        except RestoreUnavailable as exc:
            # Do no harm: finish the film with the plain dialogue and say why.
            self.state.setdefault("warnings", []).append(f"AI restoration skipped: {exc}")
            self._emit("restore", message=str(exc))
            return "skipped"
        self.state["data"]["restore"] = rep
        return None

    def _make_preview_files(self, start_s: float, seconds: float) -> None:
        """Two short FLAC files for A/B listening: without and with restoration."""
        import numpy as np

        from .audio.io import AudioReader, AudioWriter, write_meta_for
        bed = DecodedTrack.load(str(self.dir / "bed.wav"))
        layout = LAYOUTS[bed.layout]
        s0, n = int(start_s * SR), int(seconds * SR)
        with AudioReader(bed) as rb:
            x = rb.read(s0, n)
        with AudioReader(DecodedTrack.load(str(self.dir / "dialogue.wav"))) as rd:
            d_plain = rd.read(s0, n)[:, 0]
        with AudioReader(DecodedTrack.load(str(self.dir / "dialogue_restored_preview.wav"))) as rr:
            d_rest = rr.read(0, n)[:, 0]
        ci = layout.index("C") if layout.has("C") else 0
        sides = self.dir / "dialogue_sides.wav"
        if Path(str(sides) + ".json").exists():
            with AudioReader(DecodedTrack.load(str(sides))) as rs:
                x = x + rs.read(s0, n)
        for name, d in (("preview_original", d_plain), ("preview_restored", d_rest)):
            y = x.copy()
            y[:, ci] += d
            peak = float(np.abs(y).max()) or 1.0
            y *= min(1.0, 0.89 / peak)
            path = str(self.dir / f"{name}.wav")
            with AudioWriter(path, layout.count) as w:
                w.write(y)
            files = encode(write_meta_for(path, layout.name, len(y)), "flac", str(self.dir / name))
            self.state["outputs"] += [{"kind": name, "file": f} for f in files]

    def _stage_mix(self) -> None:
        target, _ = self._sources()
        restored = self.dir / "dialogue_restored.wav"
        dia_path = str(restored) if restored.exists() and self.spec.dialogue_restoration.enabled else str(
            self.dir / "dialogue.wav")
        sides = self.dir / "dialogue_sides.wav"
        rep = mix(DecodedTrack.load(str(self.dir / "bed.wav")), DecodedTrack.load(dia_path), target.track,
                  str(self.dir / "final.wav"), on_progress=lambda p, m: self._emit("mix", progress=p, message=m),
                  sides=DecodedTrack.load(str(sides)) if Path(str(sides) + ".json").exists() else None)
        self.state["data"]["mix"] = rep

    def _out_dir(self) -> Path:
        if self.spec.output.output_dir:
            return Path(self.spec.output.output_dir)
        tgt = next(t for t in self._tracks() if t["key"] == self.state["data"]["target"])
        return Path(tgt["file"]).parent

    def _out_base(self) -> str:
        tgt = next(t for t in self._tracks() if t["key"] == self.state["data"]["target"])
        lang = tgt.get("language") or "target"
        stem = Path(tgt["file"]).stem
        return str(self._out_dir() / f"{stem} - {lang} {self.spec.output.layout} AUDIO FUSION")

    def _stage_encode(self) -> None:
        self._out_dir().mkdir(parents=True, exist_ok=True)
        final = DecodedTrack.load(str(self.dir / "final.wav"))
        codec, kbps = self._output_format()
        if codec == "stems_714" and final.layout != "7.1.4":
            raise ValueError("Atmos stems need the 7.1.4 output layout")
        files = encode(final, codec, self._out_base(), bitrate_kbps=kbps)
        self.state["outputs"] += [{"kind": "audio", "file": f} for f in files]
        if self.spec.output.keep_stems:
            stem_dir = Path(self._out_base() + "_stems")
            stem_dir.mkdir(parents=True, exist_ok=True)
            rb = json.loads((self.dir / "rebuild_report.json").read_text(encoding="utf-8"))
            names = ["bed", "dialogue"] + (["dialogue_sides"] if rb.get("side_dialogue_seconds") else [])
            for name in names:
                src = DecodedTrack.load(str(self.dir / f"{name}.wav"))
                fmt = "flac" if LAYOUTS[src.layout].count <= 8 else "pcm"  # FLAC holds at most 8 channels
                label = {"bed": "ME bed", "dialogue": "dialogue", "dialogue_sides": "dialogue other channels"}[name]
                files = encode(src, fmt, str(stem_dir / label))
                self.state["outputs"] += [{"kind": f"stem_{name}", "file": f} for f in files]

    def _stage_qc(self) -> None:
        target, _ = self._sources()
        final = DecodedTrack.load(str(self.dir / "final.wav"))
        rb = json.loads((self.dir / "rebuild_report.json").read_text(encoding="utf-8"))
        self.state["data"]["qc"] = check(final, target.track, rb, self.state["data"].get("mix", {}))
        report_path = Path(self._out_base() + " - report.json")
        report = {"spec": self.spec.model_dump(), "scores": self.state["data"].get("scores"),
                  "sync": self.state["data"].get("sync"), "rebuild": rb, "mix": self.state["data"].get("mix"),
                  "restore": self.state["data"].get("restore"), "qc": self.state["data"]["qc"]}
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        self.state["outputs"].append({"kind": "report", "file": str(report_path)})

    def _stage_mux(self) -> str | None:
        target_file = self.spec.output.mux_into
        if not target_file:
            return "skipped"
        audio = next(o["file"] for o in self.state["outputs"] if o["kind"] == "audio")
        if self._output_format()[0] == "stems_714":
            return "skipped"
        info = inspect(target_file)
        tgt = next(t for t in self._tracks() if t["key"] == self.state["data"]["target"])
        lang = tgt.get("language") or "und"
        name = self.spec.output.track_name or f"{lang.upper()} {self.spec.output.layout} AUDIO FUSION"
        tracks = [MuxTrack(file=target_file, id=t.id) for t in info.tracks if t.type == "video"]
        tracks.append(MuxTrack(file=audio, id=0, language=lang, name=name, default=True))
        if self.spec.output.keep_original_audio:
            tracks += [MuxTrack(file=target_file, id=t.id, default=False) for t in info.tracks if t.type == "audio"]
        tracks += [MuxTrack(file=target_file, id=t.id) for t in info.tracks if t.type == "subtitles"]
        out = str(Path(target_file).with_name(Path(target_file).stem + " - AUDIO FUSION.mkv"))
        res = mux(MuxSpec(output=out, tracks=tracks),
                  on_progress=lambda p: self._emit("mux", progress=p, message="Writing MKV"))
        self.state["outputs"].append({"kind": "mkv", "file": res["output"]})
        return None


def run_job(spec: JobSpec, job_dir: str, on_event: EventFn | None = None) -> dict:
    return Pipeline(spec, job_dir, on_event=on_event).run()
