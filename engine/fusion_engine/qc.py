"""Quality checks that need no reference soundtrack."""

from __future__ import annotations

import numpy as np

from .audio.io import SR, AudioReader, DecodedTrack
from .layouts import LAYOUTS
from .mix import _stereo
from .sync import xcorr_peak


def check(final: DecodedTrack, target: DecodedTrack, rebuild_report: dict, mix_report: dict) -> dict:
    layout = LAYOUTS[final.layout]
    n = int(4 * SR)
    results: list[dict] = []
    with AudioReader(final) as rf, AudioReader(target) as rt:
        starts = np.linspace(0, max(0, rf.frames - n), 16).astype(int)
        rms = np.zeros(layout.count)
        clipped = 0
        lags = []
        for s in starts:
            x = rf.read(int(s), n)
            rms += (x ** 2).mean(axis=0)
            clipped += int((np.abs(x) >= 0.999).sum())
            a = _stereo(x, layout).mean(axis=1)
            b = _stereo(rt.read(int(s), n), rt.layout).mean(axis=1)
            if a.std() > 1e-4 and b.std() > 1e-4:
                lag, score = xcorr_peak(a[::4], b[::4], max_lag=200)
                lags.append(lag * 4)
        rms = np.sqrt(rms / len(starts))
    silent = [c for c, v in zip(layout.channels, rms, strict=False) if v < 1e-5 and c != "LFE"]
    results.append({"check": "Channels present", "status": "fail" if silent else "pass",
                    "detail": f"Silent: {', '.join(silent)}" if silent else "All channels carry sound"})
    results.append({"check": "Clipping", "status": "pass" if clipped == 0 else "warn",
                    "detail": f"{clipped} clipped samples in spot checks"})
    med_lag = int(np.median(lags)) if lags else 0
    results.append({"check": "Sync held", "status": "pass" if abs(med_lag) <= 8 else "fail",
                    "detail": f"Output vs original offset: {med_lag} samples"})
    results.append({"check": "Loudness matched", "status": "pass" if abs(mix_report.get("gain_db", 0)) < 12 else "warn",
                    "detail": f"Target {mix_report.get('target_lufs')} LUFS, gain {mix_report.get('gain_db')} dB"})
    fb = rebuild_report.get("fallback_seconds", 0)
    results.append({"check": "Genuine source coverage", "status": "pass" if fb < 30 else "warn",
                    "detail": f"{fb} s kept as the original mix (parts missing or different in the donors)"})
    overall = "fail" if any(r["status"] == "fail" for r in results) else (
        "warn" if any(r["status"] == "warn" for r in results) else "pass")
    return {"overall": overall, "checks": results}
