"""Optional neural dialogue separation for the centre channel (off by default).

The cross-version estimate in rebuild.py is exact wherever two language versions agree.
Where every version has dialogue at the same moment, no pair agrees, and that estimate can
only remove part of the old dialogue. This module runs a neural voice/rest separation model
on such blocks only, and rebuild.py blends its result in proportion to the disagreement.

Backends (through the `audio-separator` package, pip install -r requirements-separate.txt):
  mdx-voc-ft   UVR-MDX-NET-Voc_FT (ONNX): good quality, the practical choice on a laptop CPU
  bs-roformer  BS-RoFormer (best quality; slow on CPU, use a GPU or the server)
"""

from .core import MODELS, SeparationUnavailable, Separator, ensure_separator

__all__ = ["MODELS", "SeparationUnavailable", "Separator", "ensure_separator"]
