from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr

from ..audio.io import SR

MODELS = {
    "mdx-voc-ft": "UVR-MDX-NET-Voc_FT.onnx",
    "bs-roformer": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
}
MODEL_DIR = Path(os.environ.get("FUSION_MODEL_DIR", Path.home() / ".audio-fusion" / "models"))


class SeparationUnavailable(RuntimeError):
    """The separation package or model is not available here."""


def ensure_separator() -> None:
    import importlib.util

    if importlib.util.find_spec("audio_separator") is None:
        raise SeparationUnavailable(
            'Neural separation is not installed. Run: pip install -r requirements-separate.txt')


class Separator:
    """Voice / rest separation of mono 48 kHz blocks. The model loads once, on first use."""

    _lock = threading.Lock()

    def __init__(self, model: str = "mdx-voc-ft") -> None:
        if model not in MODELS:
            raise ValueError(f"Unknown separation model {model!r}")
        ensure_separator()
        self.model = model
        self._sep = None
        self._tmp = tempfile.TemporaryDirectory(prefix="fusion-sep-")
        self.calls = 0

    def _load(self):
        if self._sep is None:
            import logging

            from audio_separator.separator import Separator as _AS  # type: ignore

            MODEL_DIR.mkdir(parents=True, exist_ok=True)
            sep = _AS(output_dir=self._tmp.name, model_file_dir=str(MODEL_DIR), log_level=logging.WARNING,
                      output_format="WAV")
            try:
                sep.load_model(model_filename=MODELS[self.model])
            except Exception as exc:  # download blocked, file corrupt...
                raise SeparationUnavailable(f"Could not load the separation model: {exc}") from exc
            self._sep = sep
        return self._sep

    def split(self, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Return (voice, rest), both mono float32 at 48 kHz and the same length as `x`."""
        n = len(x)
        if n == 0 or float(np.abs(x).max()) < 1e-6:
            return np.zeros(n, np.float32), x.astype(np.float32)
        with self._lock:
            sep = self._load()
            self.calls += 1
            src = Path(self._tmp.name) / f"in{self.calls}.wav"
            # Most separation models are trained at 44.1 kHz.
            sf.write(src, soxr.resample(x, SR, 44100, quality="HQ"), 44100, subtype="FLOAT")
            outs = sep.separate(str(src))
            voice = rest = None
            for name in outs:
                path = Path(name) if Path(name).is_absolute() else Path(self._tmp.name) / name
                y, sr = sf.read(path, dtype="float32", always_2d=True)
                y = y.mean(axis=1)
                if sr != SR:
                    y = soxr.resample(y, sr, SR, quality="HQ")
                y = y[:n] if len(y) >= n else np.pad(y, (0, n - len(y)))
                if "(Vocals)" in path.name:
                    voice = y
                else:
                    rest = y
                path.unlink(missing_ok=True)
            src.unlink(missing_ok=True)
        if voice is None:
            voice = x - rest if rest is not None else np.zeros(n, np.float32)
        if rest is None:
            rest = x - voice
        return voice.astype(np.float32), rest.astype(np.float32)

    def close(self) -> None:
        self._tmp.cleanup()
