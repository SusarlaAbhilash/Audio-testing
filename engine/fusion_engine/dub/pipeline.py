"""Run a dubbing job: stages with checkpoints, progress events, a review pause and cancellation.

Stages: inspect -> decode -> separate -> transcribe -> speakers -> translate -> [review]
        -> voice -> mix -> encode -> mux
The lines live in lines.json in the job folder. After the review pause (or after the job is done), edits
to lines are applied by running the job again: only lines whose Telugu text, speaker or timing changed are
voiced again, then the mix, encode and mux stages run.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr

from ..audio.io import SR, AudioReader, DecodedTrack, decode_track
from ..encode import encode
from ..layouts import LAYOUTS
from ..mkvtools import MuxSpec, MuxTrack, inspect, mux
from ..tools import ToolError
from .audio import (
    build_soundtrack,
    channel_levels,
    dialogue_channel_names,
    match_tone,
    mono_mix,
    plan_length,
    render_line,
    same_voice_levels,
    split_dialogue,
    stretch,
    trim_silence,
    voice_channels,
)
from .backends import DubUnavailable, check_backends
from .lines import Line, assign_short_lines, available_time, choose_translation, cluster_speakers, make_lines
from .spec import DubSpec
from .telugu import clean_for_speech, estimate_seconds

STAGES = [
    ("inspect", "Inspect file", 1),
    ("decode", "Decode audio", 4),
    ("separate", "Separate dialogue from music and effects", 25),
    ("transcribe", "Transcribe and number the lines", 12),
    ("speakers", "Find the speakers", 3),
    ("translate", "Translate to Telugu", 8),
    ("review", "Review lines", 0),
    ("voice", "Telugu voices", 35),
    ("mix", "Place lines and mix", 6),
    ("encode", "Encode", 4),
    ("mux", "Mux into MKV", 2),
]
REDO_AFTER_EDIT = ("voice", "mix", "encode", "mux")
OWN_REF_MIN_S = 2.5  # lines at least this long are voiced from their own original audio (keeps the emotion)
SPEAKER_REF_S = 8.0
SPEAKER_THRESHOLD = {"ecapa": 0.55, "mfcc": 0.9}

Event = dict


class JobCancelled(Exception):
    pass


class Backends:
    """Factories for the models; tests replace these with stand-ins."""

    def separator(self, model: str):
        from ..separate.core import SeparationUnavailable, Separator

        try:
            return Separator(model)
        except SeparationUnavailable as exc:
            raise DubUnavailable(f"{exc}. Run: pip install -r requirements-dub.txt") from exc

    def transcriber(self, model: str):
        from .backends import Transcriber

        return Transcriber(model)

    def speaker_model(self):
        from .backends import SpeakerModel

        return SpeakerModel()

    def translator(self, source: str, quality: str):
        from .backends import Translator

        return Translator(source, quality)

    def voice(self):
        from .backends import VoiceModel

        return VoiceModel()

    def check(self, spec: DubSpec) -> None:
        missing = check_backends(spec.source_language)
        if missing:
            raise DubUnavailable("AI dubbing needs: " + ", ".join(missing)
                                 + ". Run: pip install -r requirements-dub.txt")


class DubPipeline:
    def __init__(self, spec: DubSpec, job_dir: str | Path, *, on_event: Callable[[Event], None] | None = None,
                 cancel: threading.Event | None = None, backends: Backends | None = None) -> None:
        self.spec = spec
        self.dir = Path(job_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.on_event = on_event or (lambda e: None)
        self.cancel = cancel or threading.Event()
        self.backends = backends or Backends()
        self.state_path = self.dir / "state.json"
        self.lines_path = self.dir / "lines.json"
        self.state = self._load_state()

    # ------------------------------------------------------------ state and lines
    def _load_state(self) -> dict:
        if self.state_path.exists():
            st = json.loads(self.state_path.read_text(encoding="utf-8"))
            st["spec"] = self.spec.model_dump()
            return st
        return {"kind": "dub", "spec": self.spec.model_dump(), "status": "queued",
                "stages": {k: {"label": lbl, "status": "waiting", "progress": 0.0, "message": ""}
                           for k, lbl, _ in STAGES},
                "data": {}, "outputs": [], "error": None, "warnings": [], "created": time.time()}

    def _save(self) -> None:
        self.state["progress"] = self.overall_progress()
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_path)

    def load_lines(self) -> list[Line]:
        return load_lines(self.dir)

    def save_lines(self, lines: list[Line]) -> None:
        save_lines(self.dir, lines)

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

    def _emit(self, stage: str, status: str | None = None, progress: float | None = None,
              message: str | None = None) -> None:
        st = self.state["stages"][stage]
        if status:
            st["status"] = status
        if progress is not None:
            st["progress"] = round(float(progress), 1)
        if message is not None:
            st["message"] = message
        self._save()
        self.on_event({"type": "stage", "stage": stage, **st, "overall": self.overall_progress()})

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise JobCancelled()

    # ------------------------------------------------------------ run
    def run(self) -> dict:
        self.state.update(status="running", error=None)
        self._save()
        try:
            for key, _, _ in STAGES:
                st = self.state["stages"][key]
                if st["status"] in ("done", "skipped"):
                    continue
                self._check_cancel()
                self._emit(key, "running", 0, "")
                result = getattr(self, f"_stage_{key}")()
                if result == "pause":
                    self._emit(key, "waiting", 0, "Check the lines, then press Create Telugu voices")
                    self.state["status"] = "review"
                    break
                self._emit(key, "skipped" if result == "skipped" else "done", 100)
            else:
                self.state["status"] = "done"
                if not self.spec.keep_working_files:
                    self.state["data"]["cleaned"] = {"bytes": self._cleanup()}
        except JobCancelled:
            self.state["status"] = "cancelled"
        except InterruptedError:
            self.state["status"] = "cancelled"
        except (ToolError, DubUnavailable, ValueError, FileNotFoundError) as exc:
            self._fail(exc, getattr(exc, "code", "job_failed"))
        except Exception as exc:
            (self.dir / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
            self._fail(exc, "internal_error")
        self._save()
        self.on_event({"type": "job", "status": self.state["status"], "error": self.state["error"],
                       "outputs": self.state["outputs"], "overall": self.overall_progress()})
        return self.state

    def _fail(self, exc: Exception, code: str) -> None:
        for k, _, _ in STAGES:
            if self.state["stages"][k]["status"] == "running":
                self.state["stages"][k]["status"] = "failed"
        self.state["status"] = "failed"
        self.state["error"] = {"code": code, "message": str(exc), "stderr": getattr(exc, "stderr", "")}

    def mark_for_rebuild(self) -> None:
        """After line edits: run voice (changed lines only), mix, encode and mux again."""
        for k in REDO_AFTER_EDIT:
            self.state["stages"][k].update(status="waiting", progress=0.0, message="")
        self.state["stages"]["review"].update(status="done", progress=100.0, message="")
        self.state["data"]["review_done"] = True
        self.state["outputs"] = []
        self.state["status"] = "queued"
        self._save()

    # ------------------------------------------------------------ helpers
    def _range(self) -> tuple[float, float]:
        dur = self.state["data"]["duration_s"]
        r = self.spec.range
        if not r:
            return 0.0, dur
        return max(0.0, r.start_s), min(dur, r.end_s if r.end_s is not None else dur)

    def _track(self, name: str) -> DecodedTrack:
        p = self.dir / f"{name}.wav"
        if not (p.exists() and Path(str(p) + ".json").exists()):
            lay = LAYOUTS[self.state["data"]["layout"]]
            if name == "src":  # cleaned-up job: decode the film's track again
                t = self.state["data"]["track"]
                decode_track(self.spec.input.file, t["stream_index"], str(p), channels=t["channels"],
                             channel_layout=t.get("channel_layout"))
            elif name == "dialogue" and (self.dir / "dialogue.flac").exists():  # kept as lossless FLAC
                decode_track(str(self.dir / "dialogue.flac"), 0, str(p), channels=lay.count, channel_layout=lay.ffmpeg)
        return DecodedTrack.load(str(p))

    def _dialogue_idx(self) -> list[int]:
        lay = LAYOUTS[self.state["data"]["layout"]]
        return [lay.index(c) for c in self.state["data"]["dialogue_channels"]]

    def _voice_of(self, start_s: float, end_s: float, levels: list[float] | None = None) -> np.ndarray:
        """The original voice of a stretch of the film, mono: the separated voice of the channels that carry
        it, weighted by their level (works after clean-up too)."""
        x = self._read("dialogue", start_s, end_s)
        lv = np.asarray(levels or [], dtype=np.float32)
        if lv.size == x.shape[1] and lv.sum() > 0:
            return (x * (lv / lv.sum())[None, :]).sum(axis=1).astype(np.float32)
        return mono_mix(x, self._dialogue_idx())

    def _read(self, name: str, start_s: float, end_s: float) -> np.ndarray:
        tr = self._track(name)
        s0, s1 = int(start_s * SR), min(tr.frames, int(end_s * SR))
        with AudioReader(tr) as rd:
            return rd.read(s0, max(0, s1 - s0))

    # ------------------------------------------------------------ stages
    def _stage_inspect(self) -> None:
        self.backends.check(self.spec)
        info = inspect(self.spec.input.file)
        t = info.track(self.spec.input.track)
        if t.type != "audio":
            raise ValueError(f"Track {self.spec.input.track} is not an audio track")
        self.state["data"].update(track=t.model_dump(), duration_s=info.duration_s or 0.0)

    def _stage_decode(self) -> None:
        t = self.state["data"]["track"]
        out = str(self.dir / "src.wav")
        if not Path(out + ".json").exists():
            decode_track(self.spec.input.file, t["stream_index"], out, channels=t["channels"],
                         channel_layout=t.get("channel_layout"), duration_s=self.state["data"]["duration_s"],
                         on_progress=lambda p: self._emit("decode", progress=p))
        src = DecodedTrack.load(out)
        self.state["data"]["layout"] = src.layout
        self.state["data"]["duration_s"] = src.frames / SR
        self.state["data"]["dialogue_channels"] = dialogue_channel_names(src.layout, self.spec.dialogue_channels)

    def _stage_separate(self) -> None:
        src = self._track("src")
        a, b = self._range()
        sep = self.backends.separator(self.spec.models.separation)
        try:
            split_dialogue(src, sep, self.state["data"]["dialogue_channels"], str(self.dir / "dialogue.wav"), a, b,
                           on_progress=lambda p: self._emit("separate", progress=p,
                                                            message="Taking the voices out of the soundtrack"),
                           cancelled=self.cancel.is_set)
        finally:
            if hasattr(sep, "close"):
                sep.close()

    def _transcribe_mix(self, x: np.ndarray) -> np.ndarray:
        """Mono for the recogniser: centre first, front sides less, surrounds and heights little, so background
        voices in the surrounds do not confuse it."""
        lay = LAYOUTS[self.state["data"]["layout"]]
        w = np.array([1.0 if c == "C" else 0.6 if c in ("L", "R") else 0.25 for c in lay.channels], np.float32)
        w[[i for i in range(lay.count) if i not in self._dialogue_idx()]] = 0.0
        if lay.name in ("1.0", "2.0"):
            w[self._dialogue_idx()] = 1.0
        return (x * (w / w.sum())[None, :]).sum(axis=1).astype(np.float32)

    def _stage_transcribe(self) -> None:
        a, b = self._range()
        x = self._transcribe_mix(self._read("dialogue", a, b))
        x16 = soxr.resample(x, SR, 16000, quality="HQ").astype(np.float32)
        asr = self.backends.transcriber(self.spec.models.asr)
        lang = self.spec.source_language
        if lang == "auto":
            lang = asr.detect_language(x16)
            if lang not in ("en", "hi"):
                raise ValueError(f"The film's language was detected as '{lang}'. AI dubbing works from English "
                                 "or Hindi: choose the language if the detection is wrong.")
        self.state["data"]["language"] = lang
        self._emit("transcribe", progress=10, message="Recognising speech (this is the long part)")
        segs = asr.transcribe(x16, lang)
        lines = make_lines(segs, offset_s=a)
        if not lines:
            raise ValueError("No speech was found in this part of the film")
        self.save_lines(lines)
        self.state["data"]["line_count"] = len(lines)

    def _stage_speakers(self) -> None:
        lines = self.load_lines()
        model = self.backends.speaker_model()
        idx = self._dialogue_idx()
        emb: dict[int, np.ndarray] = {}
        for i, ln in enumerate(lines):
            self._check_cancel()
            dlg = self._read("dialogue", ln.start, ln.end)
            lv = same_voice_levels(dlg, voice_channels(channel_levels(dlg)))
            ln.levels = [round(float(v), 6) for v in lv]
            if ln.duration >= 0.8:
                emb[ln.id] = model.embed((dlg * (lv / lv.sum())[None, :]).sum(axis=1) if lv.sum() > 0
                                         else mono_mix(dlg, idx))
            if i % 20 == 0:
                self._emit("speakers", progress=i / len(lines) * 100)
        if getattr(model, "kind", "") == "mfcc" and len(emb) > 2:
            # the built-in fingerprint: compare lines relative to this film's average voice
            M = np.stack(list(emb.values()))
            mu, sd = M.mean(axis=0), M.std(axis=0) + 1e-6
            emb = {k: (v - mu) / sd for k, v in emb.items()}
            emb = {k: v / (np.linalg.norm(v) + 1e-9) for k, v in emb.items()}
        long_ = {k: v for k, v in emb.items() if next(ln for ln in lines if ln.id == k).duration >= 1.5}
        thr = SPEAKER_THRESHOLD.get(getattr(model, "kind", "ecapa"), 0.5)
        assigned = cluster_speakers(long_ or emb, thr)
        assign_short_lines(lines, emb, assigned)
        speakers = {}
        for ln in lines:
            sp = speakers.setdefault(ln.speaker, {"name": f"Speaker {ln.speaker[1:]}", "lines": 0, "seconds": 0.0})
            sp["lines"] += 1
            sp["seconds"] = round(sp["seconds"] + ln.duration, 2)
        self.state["data"]["speakers"] = speakers
        self.state["data"]["speaker_model"] = getattr(model, "kind", "")
        self.save_lines(lines)

    def _stage_translate(self) -> None:
        lines = self.load_lines()
        todo = [i for i, ln in enumerate(lines) if not ln.edited and not ln.telugu]
        if todo:
            tr = self.backends.translator(self.state["data"]["language"], self.spec.models.translation)
            end = self.state["data"]["duration_s"]
            for k in range(0, len(todo), 16):
                self._check_cancel()
                batch = todo[k:k + 16]
                cands = tr.candidates([lines[i].source for i in batch])
                for i, c in zip(batch, cands, strict=True):
                    ln = lines[i]
                    ln.candidates = c
                    ln.telugu = choose_translation(c, ln.duration, available_time(lines, i, self.spec.fit.overflow_s, end),
                                                   self.spec.fit.max_speedup, self.spec.fit.max_slowdown)
                    ln.status = "translated" if ln.telugu else "failed"
                    if not ln.telugu:
                        ln.error = "No Telugu translation"
                self.save_lines(lines)
                self._emit("translate", progress=(k + len(batch)) / len(todo) * 100)

    def _stage_review(self) -> str | None:
        if self.spec.mode == "auto" or self.state["data"].get("review_done"):
            return "skipped"
        return "pause"

    def _speaker_reference(self, lines: list[Line], speaker: str, cache: dict) -> tuple[np.ndarray, str]:
        """A clean ~8 s sample of a speaker: their longest lines, joined with short pauses."""
        if speaker in cache:
            return cache[speaker]
        own = sorted((ln for ln in lines if ln.speaker == speaker and ln.duration >= 1.0 and not ln.keep_original),
                     key=lambda ln: -ln.duration) or [ln for ln in lines if ln.speaker == speaker]
        parts, texts, total = [], [], 0.0
        for ln in own:
            seg = trim_silence(self._voice_of(ln.start, ln.end, ln.levels))
            parts += [seg, np.zeros(int(0.25 * SR), np.float32)]
            texts.append(ln.source)
            total += len(seg) / SR
            if total >= SPEAKER_REF_S:
                break
        ref = np.concatenate(parts) if parts else np.zeros(SR, np.float32)
        cache[speaker] = (ref[: int(12 * SR)], " ".join(texts))
        return cache[speaker]

    def _stage_voice(self) -> None:
        lines = self.load_lines()
        voice_dir = self.dir / "voices"
        voice_dir.mkdir(exist_ok=True)
        end = self.state["data"]["duration_s"]
        todo = []
        for i, ln in enumerate(lines):
            if ln.keep_original:
                ln.status, ln.error = "kept", ""
                continue
            text = clean_for_speech(ln.telugu)
            if not text:
                ln.status, ln.error = "failed", "No Telugu text"
                continue
            avail = available_time(lines, i, self.spec.fit.overflow_s, end)
            target, note = plan_length(estimate_seconds(text), ln.duration, avail, self.spec.fit.max_speedup,
                                       self.spec.fit.max_slowdown)
            key = hashlib.sha1(f"{text}|{ln.speaker}|{ln.start:.3f}|{ln.end:.3f}|{target:.2f}".encode()).hexdigest()[:16]
            if ln.voice_key == key and (voice_dir / f"{ln.id:05d}.wav").exists():
                continue
            todo.append((i, text, target, note, key))
        if not todo:
            self.save_lines(lines)
            return
        model = self.backends.voice()
        refs: dict = {}
        for n, (i, text, target, note, key) in enumerate(todo):
            self._check_cancel()
            ln = lines[i]
            orig = self._voice_of(ln.start, ln.end, ln.levels)
            if ln.duration >= OWN_REF_MIN_S:
                ref, ref_text = trim_silence(orig)[: int(10 * SR)], ln.source  # its own words: same emotion
            else:
                ref, ref_text = self._speaker_reference(lines, ln.speaker, refs)
            try:
                y = model.speak(text, ref, ref_text, seconds=target)
            except Exception as exc:  # one bad line must not stop the film
                ln.status, ln.error = "failed", f"Voice failed: {exc}"
                continue
            y = trim_silence(y)
            gen_len = len(y) / SR
            if gen_len > 0 and abs(gen_len - target) / target > 0.03:
                ratio = gen_len / target
                lim = (1 / self.spec.fit.max_speedup, 1 / self.spec.fit.max_slowdown)
                ratio = min(max(ratio, 1 / lim[1]), 1 / lim[0])  # never beyond the allowed speed change
                y = stretch(y, int(round(len(y) / ratio)))
            y = match_tone(y, orig)
            fade = min(len(y) // 4, int(0.01 * SR))
            if fade:
                y[:fade] *= np.linspace(0, 1, fade)
                y[-fade:] *= np.linspace(1, 0, fade)
            sf.write(voice_dir / f"{ln.id:05d}.wav", y.astype(np.float32), SR, subtype="FLOAT")
            ln.fit = {"target_s": round(target, 3), "generated_s": round(gen_len, 3), "final_s": round(len(y) / SR, 3),
                      "speed": round(gen_len / (len(y) / SR), 3) if len(y) else 1.0, "note": note}
            ln.voice_key, ln.status, ln.error = key, "voiced", ""
            if n % 5 == 0 or n == len(todo) - 1:
                self.save_lines(lines)
                self._emit("voice", progress=(n + 1) / len(todo) * 100, message=f"Line {ln.id} of {len(lines)}")
        self.save_lines(lines)
        failed = sum(1 for ln in lines if ln.status == "failed")
        if failed:
            self.state["warnings"] = [w for w in self.state.get("warnings", []) if not w.startswith("Lines not voiced")]
            self.state["warnings"].append(f"Lines not voiced: {failed}. They keep silence; see the lines list.")

    def _stage_mix(self) -> None:
        lines = self.load_lines()
        src, dialogue = self._track("src"), self._track("dialogue")
        nch = LAYOUTS[src.layout].count
        placed, windows = [], []
        for ln in lines:
            p = self.dir / "voices" / f"{ln.id:05d}.wav"
            if ln.keep_original or ln.status != "voiced" or not p.exists():
                continue  # not dubbed: the original voice stays exactly as it was
            y = sf.read(p, dtype="float32")[0]
            levels = np.array(ln.levels or [0.0] * nch, dtype=np.float32)
            if levels.max() <= 0:  # no measurable original voice: dialogue channels at a safe level
                levels = np.zeros(nch, np.float32)
                levels[self._dialogue_idx()] = 0.1
            placed.append((int(round(ln.start * SR)), render_line(y, levels)))
            windows.append((ln.start, ln.end, (levels > 0).astype(np.float32)))
        keep = self.spec.output.keep_stems
        build_soundtrack(src, dialogue, windows, placed, str(self.dir / "final.wav"),
                         out_me=str(self.dir / "me.wav") if keep else None,
                         out_telugu=str(self.dir / "telugu_dialogue.wav") if keep else None,
                         on_progress=lambda p: self._emit("mix", progress=p))
        self.state["data"]["voiced_lines"] = len(placed)

    def _out_base(self) -> str:
        src = Path(self.spec.input.file)
        out_dir = Path(self.spec.output.output_dir) if self.spec.output.output_dir else src.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        tag = " (part)" if self.spec.range else ""
        return str(out_dir / f"{src.stem} - TELUGU AI DUB{tag}")

    def _stage_encode(self) -> None:
        final = DecodedTrack.load(str(self.dir / "final.wav"))
        codec, kbps = self.spec.output.codec, self.spec.output.bitrate_kbps
        if codec == "match":  # the same kind of track as the film's own (as free encoders allow)
            from ..encode import match_format

            t = self.state["data"]["track"]
            codec, kbps, note = match_format(t["codec"], t.get("bitrate_kbps"), LAYOUTS[final.layout].count)
            self.state["data"]["format"] = {"source_codec": t["codec"], "codec": codec, "bitrate_kbps": kbps,
                                            "note": note}
        files = encode(final, codec, self._out_base(), bitrate_kbps=kbps)
        self.state["outputs"] = [{"kind": "audio", "file": f} for f in files]
        if self.spec.output.keep_stems:
            stem_dir = Path(self._out_base() + "_stems")
            stem_dir.mkdir(parents=True, exist_ok=True)
            for name, label in (("me", "ME bed"), ("telugu_dialogue", "Telugu dialogue")):
                p = self.dir / f"{name}.wav"
                if p.exists():
                    tr = DecodedTrack.load(str(p))
                    fmt = "flac" if LAYOUTS[tr.layout].count <= 8 else "pcm"
                    for f in encode(tr, fmt, str(stem_dir / label)):
                        self.state["outputs"].append({"kind": "stem_" + name, "file": f})
        lines = self.load_lines()
        srt = Path(self._out_base() + " - Telugu.srt")
        srt.write_text(to_srt(lines), encoding="utf-8")
        self.state["outputs"].append({"kind": "subtitles", "file": str(srt)})

    def _stage_mux(self) -> str | None:
        target = self.spec.output.mux_into
        if not target or self.state["data"].get("format", {}).get("codec", self.spec.output.codec) == "stems_714":
            return "skipped"
        audio = next(o["file"] for o in self.state["outputs"] if o["kind"] == "audio")
        srt = next((o["file"] for o in self.state["outputs"] if o["kind"] == "subtitles"), None)
        info = inspect(target)
        layout = self.state["data"]["layout"]
        name = self.spec.output.track_name or f"TELUGU {layout} AI DUB"
        tracks = [MuxTrack(file=target, id=t.id) for t in info.tracks if t.type == "video"]
        tracks.append(MuxTrack(file=audio, id=0, language="tel", name=name, default=True))
        if self.spec.output.keep_original_audio:
            tracks += [MuxTrack(file=target, id=t.id, default=False) for t in info.tracks if t.type == "audio"]
        if srt:
            tracks.append(MuxTrack(file=srt, id=0, language="tel", name="Telugu (AI dub script)", default=False))
        tracks += [MuxTrack(file=target, id=t.id) for t in info.tracks if t.type == "subtitles"]
        tag = " (part)" if self.spec.range else ""
        out = str(Path(target).with_name(Path(target).stem + f" - TELUGU AI DUB{tag}.mkv"))
        res = mux(MuxSpec(output=out, tracks=tracks), on_progress=lambda p: self._emit("mux", progress=p))
        self.state["outputs"].append({"kind": "mkv", "file": res["output"]})
        return None

    def _cleanup(self) -> int:
        """Free space but keep what edits and the line players need: lines, voices and the separated original
        voice (as lossless FLAC). The film's own track is decoded again from the film when needed."""
        freed = 0
        dlg = self.dir / "dialogue.wav"
        if dlg.exists() and not (self.dir / "dialogue.flac").exists():
            tr = DecodedTrack.load(str(dlg))
            if LAYOUTS[tr.layout].count <= 8:
                encode(tr, "flac", str(self.dir / "dialogue"))
        names = ["src", "final", "me", "telugu_dialogue"] + (["dialogue"] if (self.dir / "dialogue.flac").exists() else [])
        for name in names:
            p = self.dir / f"{name}.wav"
            if p.exists():
                freed += p.stat().st_size
                p.unlink()
            Path(str(p) + ".json").unlink(missing_ok=True)
        return freed


# ------------------------------------------------------------------ lines file

def load_lines(job_dir: str | Path) -> list[Line]:
    p = Path(job_dir) / "lines.json"
    if not p.exists():
        return []
    out = []
    for d in json.loads(p.read_text(encoding="utf-8")):
        d.pop("duration", None)
        out.append(Line(**d))
    return out


def save_lines(job_dir: str | Path, lines: list[Line]) -> None:
    p = Path(job_dir) / "lines.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps([ln.as_dict() for ln in lines], indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _ts(t: float) -> str:
    h, rem = divmod(max(0.0, t), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s - int(s)) * 1000)):03d}"


def to_srt(lines: list[Line]) -> str:
    out = []
    for n, ln in enumerate((ln for ln in lines if ln.telugu), 1):
        out.append(f"{n}\n{_ts(ln.start)} --> {_ts(ln.end)}\n{ln.telugu}\n")
    return "\n".join(out)
