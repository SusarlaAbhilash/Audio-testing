"""Hybrid mode client: send only the dialogue stem to an AUDIO FUSION server for AI restoration.

The laptop runs the whole job; when it reaches the restoration stage it encodes the dialogue
stem to FLAC (mono, far smaller than the film), uploads it, asks the server to restore it,
waits, downloads the result and carries on locally.

Configuration (first match wins):
  1. environment variables FUSION_REMOTE_URL and FUSION_REMOTE_TOKEN
  2. remote.json in the jobs folder: {"url": "...", "token": "..."} (the web app's System page writes it)
"""

from __future__ import annotations

import http.client
import json
import os
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, urlsplit


class RemoteError(RuntimeError):
    def __init__(self, message: str, code: str = "remote_failed") -> None:
        super().__init__(message)
        self.code = code


def load_config(jobs_dir: str | Path | None) -> dict | None:
    url = os.environ.get("FUSION_REMOTE_URL")
    if url:
        return {"url": url.rstrip("/"), "token": os.environ.get("FUSION_REMOTE_TOKEN", "")}
    if jobs_dir:
        p = Path(jobs_dir) / "remote.json"
        if p.exists():
            cfg = json.loads(p.read_text(encoding="utf-8"))
            if cfg.get("url"):
                return {"url": cfg["url"].rstrip("/"), "token": cfg.get("token", "")}
    return None


class RemoteClient:
    def __init__(self, url: str, token: str = "", timeout: float = 120.0) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise RemoteError(f"Not a valid server address: {url}", "bad_remote_url")
        self.scheme, self.host, self.port = parts.scheme, parts.hostname, parts.port
        self.base = parts.path.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _conn(self) -> http.client.HTTPConnection:
        cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        return cls(self.host, self.port, timeout=self.timeout)

    def _headers(self, extra: dict | None = None) -> dict:
        h = {"Accept": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        h.update(extra or {})
        return h

    @staticmethod
    def _check(resp: http.client.HTTPResponse, body: bytes) -> dict:
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            data = {}
        if resp.status >= 400:
            err = data.get("error") or data.get("detail") or {}
            msg = err.get("message") if isinstance(err, dict) else str(err)
            code = "remote_unauthorized" if resp.status == 401 else "remote_failed"
            raise RemoteError(f"Server answered {resp.status}: {msg or resp.reason}", code)
        return data

    def request(self, method: str, path: str, payload: dict | None = None) -> dict:
        conn = self._conn()
        try:
            body = json.dumps(payload).encode() if payload is not None else None
            conn.request(method, self.base + path, body=body,
                         headers=self._headers({"Content-Type": "application/json"} if body else None))
            resp = conn.getresponse()
            return self._check(resp, resp.read())
        except (OSError, http.client.HTTPException) as exc:
            raise RemoteError(f"Cannot reach the server: {exc}", "remote_unreachable") from exc
        finally:
            conn.close()

    def health(self) -> dict:
        return self.request("GET", "/api/v1/health")

    def upload(self, path: str, on_progress: Callable[[float], None] | None = None) -> str:
        """Stream a file to /api/v1/uploads (multipart). Returns its path on the server."""
        boundary = uuid.uuid4().hex
        name = Path(path).name
        head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{quote(name)}\"\r\n"
                f"Content-Type: application/octet-stream\r\n\r\n").encode()
        tail = f"\r\n--{boundary}--\r\n".encode()
        size = os.path.getsize(path)
        conn = self._conn()
        try:
            conn.putrequest("POST", self.base + "/api/v1/uploads")
            for k, v in self._headers({"Content-Type": f"multipart/form-data; boundary={boundary}",
                                       "Content-Length": str(len(head) + size + len(tail))}).items():
                conn.putheader(k, v)
            conn.endheaders()
            conn.send(head)
            sent = 0
            with open(path, "rb") as fh:
                while chunk := fh.read(4 * 1024 * 1024):
                    conn.send(chunk)
                    sent += len(chunk)
                    if on_progress:
                        on_progress(sent / max(1, size) * 100)
            conn.send(tail)
            resp = conn.getresponse()
            return self._check(resp, resp.read())["path"]
        except (OSError, http.client.HTTPException) as exc:
            raise RemoteError(f"Upload failed: {exc}", "remote_unreachable") from exc
        finally:
            conn.close()

    def download(self, path: str, dest: str) -> None:
        conn = self._conn()
        try:
            conn.request("GET", self.base + path, headers=self._headers())
            resp = conn.getresponse()
            if resp.status >= 400:
                self._check(resp, resp.read())
            with open(dest, "wb") as fh:
                while chunk := resp.read(4 * 1024 * 1024):
                    fh.write(chunk)
        except (OSError, http.client.HTTPException) as exc:
            raise RemoteError(f"Download failed: {exc}", "remote_unreachable") from exc
        finally:
            conn.close()

    def restore(self, flac_path: str, dest_flac: str, *, model: str, strength: float, above_cutoff_only: bool,
                on_progress: Callable[[float, str], None] | None = None,
                cancelled: Callable[[], bool] | None = None, poll_s: float = 2.0) -> dict:
        """Upload a dialogue stem, restore it on the server, download the result. Returns the server's report."""
        def prog(p: float, m: str) -> None:
            if on_progress:
                on_progress(p, m)

        self.health()
        remote_path = self.upload(flac_path, on_progress=lambda p: prog(p * 0.3, "Uploading dialogue to the server"))
        job_id = self.request("POST", "/api/v1/remote/restore", {
            "path": remote_path, "model": model, "strength": strength, "above_cutoff_only": above_cutoff_only,
        })["job_id"]
        while True:
            if cancelled and cancelled():
                self.request("POST", f"/api/v1/jobs/{job_id}/cancel")
                raise InterruptedError("Cancelled")
            st = self.request("GET", f"/api/v1/jobs/{job_id}")["state"]
            if st["status"] == "done":
                break
            if st["status"] in ("failed", "cancelled", "interrupted"):
                err = (st.get("error") or {}).get("message", st["status"])
                raise RemoteError(f"Restoration on the server {st['status']}: {err}")
            prog(30 + 0.6 * float(st.get("progress", 0)), st.get("message") or "Restoring on the server")
            time.sleep(poll_s)
        outputs = st.get("outputs", [])
        idx = next(i for i, o in enumerate(outputs) if o["kind"] == "restored")
        prog(92, "Downloading the restored dialogue")
        self.download(f"/api/v1/jobs/{job_id}/file?index={idx}", dest_flac)
        report = st.get("report") or {}
        try:  # tidy up the server's working files
            self.request("DELETE", f"/api/v1/jobs/{job_id}")
        except RemoteError:
            pass
        return report
