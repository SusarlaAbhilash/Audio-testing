"""Model backends for dubbing. All run offline once their model files are downloaded (first use).

  Transcriber   faster-whisper (Whisper large-v3-turbo by default): text with word timestamps
  Translator    IndicTrans2 (AI4Bharat): English -> Telugu, Hindi -> Telugu, several candidates per line
  VoiceModel    IndicF5 (AI4Bharat): Telugu speech in the voice of a reference clip, at an exact length
  SpeakerModel  SpeechBrain ECAPA speaker embeddings (built-in MFCC fallback needs no download)

Models download into FUSION_MODEL_DIR (default ~/.audio-fusion/models) through the Hugging Face cache, so
after the first run everything works without the internet. Missing packages raise DubUnavailable with
the pip command to run.
"""

from __future__ import annotations

import importlib.util
import inspect
import os
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr

from ..audio.io import SR
from ..separate.core import MODEL_DIR

HF_HOME = MODEL_DIR / "hf"


class DubUnavailable(RuntimeError):
    code = "dub_unavailable"


def _need(module: str, what: str) -> None:
    if importlib.util.find_spec(module) is None:
        raise DubUnavailable(f"{what} is not installed. Run: pip install -r requirements-dub.txt")


def _hf_env() -> None:
    HF_HOME.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(HF_HOME))


def torch_device() -> str:
    try:
        import torch

        if torch.cuda.is_available():
            free, _ = torch.cuda.mem_get_info()
            if free > 3.5e9:  # smaller GPUs run out of memory with these models; the CPU is safer
                return "cuda"
    except Exception:
        pass
    return "cpu"


# ------------------------------------------------------------------ speech recognition

@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


class Transcriber:
    def __init__(self, model: str = "large-v3-turbo") -> None:
        _need("faster_whisper", "Speech recognition (faster-whisper)")
        _hf_env()
        from faster_whisper import WhisperModel

        dev = "cuda" if torch_device() == "cuda" else "cpu"
        self.model = WhisperModel(model, device=dev, compute_type="float16" if dev == "cuda" else "int8",
                                  download_root=str(MODEL_DIR / "whisper"))

    def detect_language(self, audio16k: np.ndarray) -> str:
        _, info = self.model.transcribe(audio16k[: 16000 * 60], beam_size=1)
        return info.language

    def transcribe(self, audio16k: np.ndarray, language: str) -> list[Segment]:
        segs, _ = self.model.transcribe(
            audio16k, language=language, beam_size=5, word_timestamps=True, vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 300}, condition_on_previous_text=False)
        out = []
        for s in segs:
            words = [Word(w.start, w.end, w.word) for w in (s.words or [])]
            out.append(Segment(s.start, s.end, s.text.strip(), words))
        return out


# ------------------------------------------------------------------ translation

LANG_CODES = {"en": "eng_Latn", "hi": "hin_Deva", "te": "tel_Telu"}


class Translator:
    """IndicTrans2. English uses the en->indic model; Hindi uses the indic->indic model."""

    def __init__(self, source: str, quality: str = "indictrans2-dist") -> None:
        _need("transformers", "Translation (transformers)")
        _need("IndicTransToolkit", "Translation (IndicTransToolkit)")
        _hf_env()
        import torch
        from IndicTransToolkit.processor import IndicProcessor
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

        if source == "en":
            name = "ai4bharat/indictrans2-en-indic-dist-200M" if quality == "indictrans2-dist" else \
                "ai4bharat/indictrans2-en-indic-1B"
        else:
            name = "ai4bharat/indictrans2-indic-indic-dist-320M" if quality == "indictrans2-dist" else \
                "ai4bharat/indictrans2-indic-indic-1B"
        self.src, self.device = LANG_CODES[source], torch_device()
        self.tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
        self.model = AutoModelForSeq2SeqLM.from_pretrained(name, trust_remote_code=True).to(self.device).eval()
        self.ip = IndicProcessor(inference=True)
        self.torch = torch

    def candidates(self, texts: list[str], n: int = 4, context: list[str] | None = None) -> list[list[str]]:
        """Up to n Telugu translations per line, best first."""
        batch = self.ip.preprocess_batch(texts, src_lang=self.src, tgt_lang="tel_Telu")
        enc = self.tok(batch, truncation=True, padding="longest", return_tensors="pt").to(self.device)
        with self.torch.no_grad():
            out = self.model.generate(**enc, num_beams=max(n, 4), num_return_sequences=n, max_length=256,
                                      use_cache=True)
        dec = self.tok.batch_decode(out, skip_special_tokens=True, clean_up_tokenization_spaces=True)
        dec = self.ip.postprocess_batch(dec, lang="tel_Telu")
        res = []
        for i in range(len(texts)):
            seen, cands = set(), []
            for c in dec[i * n:(i + 1) * n]:
                c = c.strip()
                if c and c not in seen:
                    seen.add(c)
                    cands.append(c)
            res.append(cands)
        return res


# ------------------------------------------------------------------ voice

class VoiceModel:
    """IndicF5: speaks Telugu text in the voice (and manner) of a short reference clip."""

    OUT_SR = 24000
    _lock = threading.Lock()

    def __init__(self) -> None:
        _need("transformers", "Telugu voice (transformers)")
        _need("f5_tts", "Telugu voice (f5-tts)")
        _hf_env()
        from transformers import AutoModel

        self.device = torch_device()
        self.model = AutoModel.from_pretrained("ai4bharat/IndicF5", trust_remote_code=True)
        try:
            self.model = self.model.to(self.device)
        except Exception:
            self.device = "cpu"
        self._tmp = tempfile.TemporaryDirectory(prefix="fusion-voice-")
        params = inspect.signature(self.model.forward).parameters
        self.exact_length = "fix_duration" in params or any(p.kind == p.VAR_KEYWORD for p in params.values())

    def speak(self, text: str, ref_audio: np.ndarray, ref_text: str, seconds: float | None = None) -> np.ndarray:
        """Telugu speech at 48 kHz (mono). With `seconds`, ask the model for exactly that length."""
        with self._lock:
            ref = Path(self._tmp.name) / "ref.wav"
            sf.write(ref, ref_audio.astype(np.float32), SR, subtype="FLOAT")
            kwargs = {}
            if seconds and self.exact_length:
                # F5 counts the reference in the total length.
                kwargs["fix_duration"] = len(ref_audio) / SR + seconds
            try:
                wav = self.model(text, ref_audio_path=str(ref), ref_text=ref_text, **kwargs)
            except TypeError:
                wav = self.model(text, ref_audio_path=str(ref), ref_text=ref_text)
        wav = np.asarray(wav)
        if wav.dtype == np.int16:
            wav = wav.astype(np.float32) / 32768.0
        return soxr.resample(wav.astype(np.float32).reshape(-1), self.OUT_SR, SR, quality="HQ")


# ------------------------------------------------------------------ speakers

class SpeakerModel:
    """Speaker embeddings. SpeechBrain ECAPA when installed, else a built-in MFCC/pitch fingerprint."""

    def __init__(self, prefer_neural: bool = True) -> None:
        self.kind = "mfcc"
        self._model = None
        if prefer_neural and importlib.util.find_spec("speechbrain") is not None:
            try:
                _hf_env()
                from speechbrain.inference.speaker import EncoderClassifier

                self._model = EncoderClassifier.from_hparams(
                    source="speechbrain/spkrec-ecapa-voxceleb", savedir=str(MODEL_DIR / "ecapa"),
                    run_opts={"device": torch_device()})
                self.kind = "ecapa"
            except Exception:
                self._model = None

    def embed(self, x48k: np.ndarray) -> np.ndarray:
        x = soxr.resample(x48k.astype(np.float32), SR, 16000, quality="HQ")
        if self._model is not None:
            import torch

            with torch.no_grad():
                e = self._model.encode_batch(torch.from_numpy(x).unsqueeze(0)).squeeze().cpu().numpy()
            return e / (np.linalg.norm(e) + 1e-9)
        return mfcc_fingerprint(x)


def mfcc_fingerprint(x16k: np.ndarray) -> np.ndarray:
    """A small voice fingerprint: mean and spread of 20 MFCCs on voiced frames, plus pitch. No download."""
    from scipy.fft import dct
    from scipy.signal import stft

    if len(x16k) < 1600:
        x16k = np.pad(x16k, (0, 1600 - len(x16k)))
    f, _, Z = stft(x16k, 16000, nperseg=512, noverlap=352)
    P = np.abs(Z) ** 2
    mel = _mel_bank(len(f), 16000, 40) @ P
    logm = np.log(mel + 1e-10)
    energy = logm.mean(axis=0)
    voiced = energy > np.percentile(energy, 40)
    c = dct(logm[:, voiced] if voiced.sum() > 5 else logm, type=2, axis=0, norm="ortho")[1:21]
    # pitch from the autocorrelation of voiced frames (80-400 Hz)
    seg = x16k[: 16000 * 6]
    ac = np.correlate(seg, seg, "full")[len(seg) - 1:]
    lo, hi = 16000 // 400, 16000 // 80
    f0 = 16000 / (lo + int(np.argmax(ac[lo:hi]))) if len(ac) > hi else 150.0
    v = np.concatenate([c.mean(axis=1), c.std(axis=1), [np.log(f0) * 4]])
    v = v - 0.0
    return v / (np.linalg.norm(v) + 1e-9)


def _mel_bank(n_freq: int, sr: int, n_mels: int) -> np.ndarray:
    def hz2mel(h):
        return 2595 * np.log10(1 + h / 700)

    def mel2hz(m):
        return 700 * (10 ** (m / 2595) - 1)

    mels = np.linspace(hz2mel(60), hz2mel(sr / 2 - 200), n_mels + 2)
    hz = mel2hz(mels)
    bins = np.floor((n_freq - 1) * 2 * hz / sr).astype(int)
    fb = np.zeros((n_mels, n_freq))
    for m in range(1, n_mels + 1):
        a, b, c = bins[m - 1], bins[m], bins[m + 1]
        for k in range(a, b):
            fb[m - 1, k] = (k - a) / max(1, b - a)
        for k in range(b, c):
            fb[m - 1, k] = (c - k) / max(1, c - b)
    return fb


def check_backends(source_language: str) -> list[str]:
    """Names of missing packages for a dubbing job (empty when everything is installed)."""
    missing = []
    for mod, name in (("faster_whisper", "faster-whisper"), ("transformers", "transformers"),
                      ("IndicTransToolkit", "IndicTransToolkit"), ("f5_tts", "f5-tts"),
                      ("audio_separator", "audio-separator")):
        if importlib.util.find_spec(mod) is None:
            missing.append(name)
    return missing
