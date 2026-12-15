"""Channel layouts.

Internally every layout uses FFmpeg's channel order, so files can be encoded
without reordering. Names:
  L R C LFE  front left/right, centre, low-frequency effects
  SL SR      surrounds beside the listener (the "surrounds" of a 5.1 mix)
  BL BR      surrounds behind the listener (7.1 only)
  TFL TFR TBL TBR  height channels (7.1.4)
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Layout:
    name: str
    channels: tuple[str, ...]
    ffmpeg: str  # FFmpeg channel layout string

    @property
    def count(self) -> int:
        return len(self.channels)

    def index(self, ch: str) -> int:
        return self.channels.index(ch)

    def has(self, ch: str) -> bool:
        return ch in self.channels


LAYOUTS: dict[str, Layout] = {
    "1.0": Layout("1.0", ("C",), "mono"),
    "2.0": Layout("2.0", ("L", "R"), "stereo"),
    "5.1": Layout("5.1", ("L", "R", "C", "LFE", "SL", "SR"), "5.1(side)"),
    "7.1": Layout("7.1", ("L", "R", "C", "LFE", "BL", "BR", "SL", "SR"), "7.1"),
    "7.1.4": Layout(
        "7.1.4",
        ("L", "R", "C", "LFE", "BL", "BR", "SL", "SR", "TFL", "TFR", "TBL", "TBR"),
        "7.1.4",
    ),
}

# FFmpeg channel names -> internal names. In 5.1 sources, "back" and "side"
# surrounds both mean the same pair, so they are normalised to SL/SR later.
FFMPEG_NAMES = {
    "FL": "L", "FR": "R", "FC": "C", "LFE": "LFE",
    "SL": "SL", "SR": "SR", "BL": "BL", "BR": "BR",
    "TFL": "TFL", "TFR": "TFR", "TBL": "TBL", "TBR": "TBR",
    "FLC": "FLC", "FRC": "FRC", "BC": "BC", "TC": "TC",
}

# Default channel counts -> layout when a file does not say.
DEFAULT_BY_COUNT = {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1", 12: "7.1.4"}


def layout_for(name: str) -> Layout:
    try:
        return LAYOUTS[name]
    except KeyError as exc:
        raise ValueError(f"Unsupported layout {name!r}. Use one of {', '.join(LAYOUTS)}") from exc


def from_channel_count(n: int) -> Layout:
    if n not in DEFAULT_BY_COUNT:
        raise ValueError(f"No default layout for {n} channels")
    return LAYOUTS[DEFAULT_BY_COUNT[n]]


def normalise_source_channels(names: list[str]) -> tuple[Layout, list[int]]:
    """Map a source's channel names to an internal layout.

    Returns the layout and, for each layout channel, the index of the source
    channel that feeds it. 5.1 files with back surrounds are treated as SL/SR.
    """
    mapped = [FFMPEG_NAMES.get(n, n) for n in names]
    n = len(mapped)
    if n == 6 and set(mapped) >= {"L", "R", "C", "LFE"}:
        mapped = ["SL" if m == "BL" else "SR" if m == "BR" else m for m in mapped]
    layout = from_channel_count(n)
    try:
        order = [mapped.index(ch) for ch in layout.channels]
    except ValueError:
        # Unknown naming: assume the file is already in FFmpeg order.
        order = list(range(n))
    return layout, order


# ITU-R BS.775 style downmix weights (to stereo), used for fallbacks and checks.
DOWNMIX_STEREO = {
    "L": (1.0, 0.0), "R": (0.0, 1.0), "C": (0.7071, 0.7071), "LFE": (0.0, 0.0),
    "SL": (0.7071, 0.0), "SR": (0.0, 0.7071), "BL": (0.7071, 0.0), "BR": (0.0, 0.7071),
    "TFL": (0.5, 0.0), "TFR": (0.0, 0.5), "TBL": (0.5, 0.0), "TBR": (0.0, 0.5),
}
