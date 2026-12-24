"""Lines of dialogue: cut from the transcript, grouped by speaker, translated to fit their time.

A line is a stretch of speech by one person between pauses. Lines are numbered 1, 2, 3, ... in time order;
each keeps its original start and end, which is where its Telugu version is placed back.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage

from .backends import Segment
from .telugu import clean_for_speech, estimate_seconds, has_telugu

PAUSE_S = 0.45  # a silence this long ends a line
MAX_LINE_S = 12.0  # longer stretches are cut at a sentence end
MIN_LINE_S = 0.35


@dataclass
class Line:
    id: int
    start: float
    end: float
    source: str
    speaker: str = "S1"
    telugu: str = ""
    candidates: list[str] = field(default_factory=list)
    edited: bool = False  # the Telugu was typed by the user: never replaced automatically
    keep_original: bool = False  # not dubbed: the original voice stays (songs, chants, lines left as they are)
    status: str = "new"  # new | translated | voiced | failed
    fit: dict = field(default_factory=dict)
    levels: list[float] = field(default_factory=list)  # original dialogue level per channel
    voice_key: str = ""  # what the current voice file was made from (text, speaker reference, length)
    error: str = ""

    @property
    def duration(self) -> float:
        return self.end - self.start

    def as_dict(self) -> dict:
        d = asdict(self)
        d["duration"] = round(self.duration, 3)
        return d


def make_lines(segments: list[Segment], offset_s: float = 0.0) -> list[Line]:
    """Turn recogniser output (with word times) into lines split at pauses and sentence ends."""
    words = []
    for s in segments:
        if s.words:
            words += [(w.start, w.end, w.text) for w in s.words if w.text.strip()]
        elif s.text.strip():
            words.append((s.start, s.end, s.text))
    lines: list[Line] = []
    cur: list[tuple[float, float, str]] = []

    def flush() -> None:
        if not cur:
            return
        text = re.sub(r"\s+", " ", "".join(w[2] if w[2].startswith(" ") else " " + w[2] for w in cur)).strip()
        st, en = cur[0][0], cur[-1][1]
        if text and en - st >= MIN_LINE_S:
            lines.append(Line(id=0, start=round(st + offset_s, 3), end=round(en + offset_s, 3), source=text))
        cur.clear()

    for w in words:
        if cur:
            gap = w[0] - cur[-1][1]
            too_long = w[1] - cur[0][0] > MAX_LINE_S and re.search(r"[.!?।]$", cur[-1][2].strip())
            if gap >= PAUSE_S or too_long:
                flush()
        cur.append(w)
    flush()
    for i, ln in enumerate(lines, 1):
        ln.id = i
    return lines


def cluster_speakers(embeddings: dict[int, np.ndarray], threshold: float) -> dict[int, str]:
    """Group lines by voice (agglomerative, cosine distance). Returns line id -> speaker id (S1, S2, ...),
    numbered by first appearance."""
    ids = list(embeddings)
    if not ids:
        return {}
    if len(ids) == 1:
        return {ids[0]: "S1"}
    X = np.stack([embeddings[i] for i in ids])
    labels = fcluster(linkage(X, method="average", metric="cosine"), t=threshold, criterion="distance")
    order: dict[int, str] = {}
    out = {}
    for i, lab in zip(ids, labels, strict=True):
        if lab not in order:
            order[lab] = f"S{len(order) + 1}"
        out[i] = order[lab]
    return out


def assign_short_lines(lines: list[Line], embeddings: dict[int, np.ndarray], assigned: dict[int, str]) -> None:
    """Lines too short to judge alone get the speaker whose voice is closest, else the previous line's."""
    centroids: dict[str, np.ndarray] = {}
    for sid in set(assigned.values()):
        vs = [embeddings[i] for i, s in assigned.items() if s == sid]
        c = np.mean(vs, axis=0)
        centroids[sid] = c / (np.linalg.norm(c) + 1e-9)
    prev = "S1"
    for ln in lines:
        if ln.id in assigned:
            ln.speaker = assigned[ln.id]
        elif ln.id in embeddings and centroids:
            e = embeddings[ln.id]
            ln.speaker = max(centroids, key=lambda s: float(centroids[s] @ e))
        else:
            ln.speaker = prev
        prev = ln.speaker


def choose_translation(candidates: list[str], slot_s: float, available_s: float, max_speedup: float = 1.25,
                       max_slowdown: float = 0.85) -> str:
    """Pick the translation that fits the line's time best: little speeding up or slowing down needed,
    no running past the time available; the model's own ranking breaks near-ties."""
    from .audio import plan_length

    best, best_score = candidates[0] if candidates else "", float("inf")
    for rank, c in enumerate(candidates):
        if not has_telugu(c):
            continue
        est = estimate_seconds(clean_for_speech(c))
        target, note = plan_length(est, slot_s, available_s, max_speedup, max_slowdown)
        speed_change = abs(np.log((est + 0.1) / (target + 0.1)))  # how much it must be sped up / slowed down
        fill = abs(np.log((target + 0.1) / (slot_s + 0.1)))  # how far it is from filling the original's time
        score = speed_change + 0.7 * fill + 0.12 * rank + (1.0 if note == "too_long" else 0.0)
        if score < best_score:
            best, best_score = c, score
    return best


def available_time(lines: list[Line], i: int, overflow_s: float, end_of_audio: float) -> float:
    """Time a line may use: its own span plus some of the silence before the next line."""
    ln = lines[i]
    nxt = lines[i + 1].start if i + 1 < len(lines) else end_of_audio
    gap = max(0.0, nxt - ln.end - 0.1)
    return ln.duration + min(overflow_s, gap)
