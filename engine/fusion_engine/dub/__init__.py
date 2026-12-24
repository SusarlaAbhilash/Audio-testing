"""AI dubbing into Telugu (offline).

The film's own sound is kept: dialogue is separated from music and effects channel by channel, each
spoken line is transcribed, translated into Telugu, voiced in the same actor's voice, fitted to the
line's original start and end, and placed back into the same channels at the same level.
See PROJECT_SPEC.md §8.14.
"""

from .spec import DubSpec

__all__ = ["DubSpec"]
