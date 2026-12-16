"""Settings from environment variables.

FUSION_JOBS_DIR     where jobs and their working files live (default: ./jobs)
FUSION_MEDIA_ROOTS  folders the app may read and write, separated by the OS path
                    separator (default: your home folder, plus drive roots on Windows)
FUSION_API_TOKEN    if set, every request needs "Authorization: Bearer <token>"
                    (required in server mode)
FUSION_SERVER       "1" on a server: requires a token and enables uploads
FUSION_WEB_DIR      built web UI (default: <repo>/web/dist)
FUSION_MAX_UPLOAD_GB  upload limit in server mode (default 20)
"""

from __future__ import annotations

import os
import string
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _default_roots() -> list[Path]:
    roots = [Path.home()]
    if sys.platform == "win32":
        roots += [Path(f"{d}:\\") for d in string.ascii_uppercase if Path(f"{d}:\\").exists()]
    elif sys.platform == "darwin":
        roots.append(Path("/Volumes"))
    else:
        roots += [p for p in (Path("/media"), Path("/mnt")) if p.exists()]
    return roots


@dataclass
class Settings:
    jobs_dir: Path = field(default_factory=lambda: Path(os.environ.get("FUSION_JOBS_DIR", "jobs")).resolve())
    media_roots: list[Path] = field(default_factory=list)
    token: str | None = field(default_factory=lambda: os.environ.get("FUSION_API_TOKEN") or None)
    server: bool = field(default_factory=lambda: os.environ.get("FUSION_SERVER") == "1")
    web_dir: Path = field(default_factory=lambda: Path(os.environ.get("FUSION_WEB_DIR", REPO / "web" / "dist")))
    max_upload_gb: float = field(default_factory=lambda: float(os.environ.get("FUSION_MAX_UPLOAD_GB", "20")))

    def __post_init__(self) -> None:
        env = os.environ.get("FUSION_MEDIA_ROOTS")
        self.media_roots = [Path(p).resolve() for p in env.split(os.pathsep) if p] if env else _default_roots()
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir = self.jobs_dir / "uploads"
        if self.server:
            self.uploads_dir.mkdir(parents=True, exist_ok=True)
            self.media_roots.append(self.uploads_dir.resolve())
            if not self.token:
                raise RuntimeError("Server mode needs FUSION_API_TOKEN to be set.")

    def allowed(self, path: str | Path) -> Path:
        """Resolve a path and make sure it sits inside an allowed folder."""
        p = Path(path).expanduser().resolve()
        for root in self.media_roots:
            try:
                p.relative_to(root)
                return p
            except ValueError:
                continue
        raise PermissionError(f"{p} is outside the allowed folders")


settings = Settings()
