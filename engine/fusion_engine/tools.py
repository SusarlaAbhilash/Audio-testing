"""Locate and run external programs (FFmpeg, MKVToolNix) safely.

Every program is called with an argument list, never a shell string.
Binaries are looked up in this order:
  1. an environment variable such as FUSION_FFMPEG
  2. the bundled folder (FUSION_BIN_DIR, default: <repo>/bin)
  3. the system PATH
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

TOOLS = ("ffmpeg", "ffprobe", "mkvmerge", "mkvextract", "mkvpropedit")

REPO_ROOT = Path(__file__).resolve().parents[2]


class ToolError(RuntimeError):
    """An external program failed or is missing."""

    def __init__(self, message: str, *, code: str = "tool_failed", stderr: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.stderr = stderr


def _exe(name: str) -> str:
    return name + ".exe" if sys.platform == "win32" else name


def find_tool(name: str) -> str | None:
    env = os.environ.get(f"FUSION_{name.upper()}")
    if env and Path(env).is_file():
        return env
    bin_dir = Path(os.environ.get("FUSION_BIN_DIR", REPO_ROOT / "bin"))
    candidate = bin_dir / _exe(name)
    if candidate.is_file():
        return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":  # default install folders, in case they are not on PATH
        for folder in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
            p = Path(folder) / "MKVToolNix" / _exe(name) if folder else None
            if p and p.is_file():
                return str(p)
    return None


def require_tool(name: str) -> str:
    path = find_tool(name)
    if not path:
        raise ToolError(
            f"{name} was not found. Install it or put it in the bin folder (see README).",
            code="tool_missing",
        )
    return path


def run(
    name: str,
    args: Sequence[str],
    *,
    check: bool = True,
    capture: bool = True,
    on_line: Callable[[str], None] | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a tool with a list of arguments. Raises ToolError on failure when check is True."""
    cmd = [require_tool(name), *[str(a) for a in args]]
    if on_line is None:
        proc = subprocess.run(
            cmd,
            capture_output=capture,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    else:
        # Stream output line by line (used for progress parsing).
        with subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as p:
            lines: list[str] = []
            assert p.stdout is not None
            for line in p.stdout:
                lines.append(line)
                on_line(line.rstrip("\n"))
            p.wait(timeout=timeout)
            proc = subprocess.CompletedProcess(cmd, p.returncode, "".join(lines), "")
    # mkvmerge returns 1 for warnings, 2 for errors.
    ok_codes = {0, 1} if name in ("mkvmerge", "mkvextract", "mkvpropedit") else {0}
    if check and proc.returncode not in ok_codes:
        tail = (proc.stderr or proc.stdout or "")[-2000:]
        raise ToolError(f"{name} failed with exit code {proc.returncode}", stderr=tail)
    return proc


def tool_versions() -> dict[str, str | None]:
    """Report which tools are available and their version line."""
    out: dict[str, str | None] = {}
    for name in TOOLS:
        path = find_tool(name)
        if not path:
            out[name] = None
            continue
        flag = "-version" if name in ("ffmpeg", "ffprobe") else "--version"
        try:
            res = subprocess.run([path, flag], capture_output=True, text=True, timeout=20)
            out[name] = (res.stdout or res.stderr).splitlines()[0].strip()
        except (OSError, subprocess.SubprocessError, IndexError):
            out[name] = "unknown"
    return out
