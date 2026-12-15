"""Optional AI dialogue restoration (off by default).

Runs only when the job's `dialogue_restoration.enabled` is true. It works on
the dialogue stem alone, never on music or effects:

  1. Find the bandwidth cut-off of the low-bitrate dialogue.
  2. Process only where someone is speaking (voice activity).
  3. Rebuild detail with the chosen backend.
  4. Keep the real voice below the cut-off; take only the new band above it.
  5. Blend with the original at the chosen strength.
  6. Verify; any segment that changes the voice too much reverts to the original.

Backends:
  dsp               built in, fast on any CPU: harmonic excitation above the cut-off
  audiosr-speech    AudioSR speech model (pip install "audio-fusion[restore-audiosr]")
  resemble-enhance  Resemble Enhance (pip install "audio-fusion[restore-resemble]")
AI backends are slow on a laptop CPU; use them for previews there and on a GPU
or the server for whole films.
"""

from .core import RestoreUnavailable, detect_cutoff, restore_dialogue

__all__ = ["RestoreUnavailable", "detect_cutoff", "restore_dialogue"]
